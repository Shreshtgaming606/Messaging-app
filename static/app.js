const state = {
  user: null,
  csrfToken: null,
  servers: [],
  dms: [],
  friends: { friends: [], incoming: [], outgoing: [], blocked: [] },
  currentServerId: null,
  currentChannelId: null,
  currentConversationId: null,
  events: null,
  eventKind: null,
  messageIds: new Set(),
  dmMessageIds: new Set(),
  authMode: "login",
  activeView: "chat",
  onboardingStep: 0,
  onboardingAvatarDraft: null,
  profileAvatarDraft: null,
  avatarEditor: null,
  pendingConfirm: null,
};

const $ = (id) => document.getElementById(id);
const AVATAR_MAX_BYTES = 5 * 1024 * 1024;
const AVATAR_OUTPUT_SIZE = 512;

const authView = $("authView");
const appView = $("appView");
const authForm = $("authForm");
const authHeading = $("authHeading");
const authSubmit = $("authSubmit");
const authMode = $("authMode");
const authError = $("authError");
const authUsername = $("authUsername");
const authPassword = $("authPassword");
const serverList = $("serverList");
const channelList = $("channelList");
const serverName = $("serverName");
const serverAvatarPreview = $("serverAvatarPreview");
const serverOwnerControls = $("serverOwnerControls");
const serverAvatarButton = $("serverAvatarButton");
const serverAvatarInput = $("serverAvatarInput");
const leaveServerButton = $("leaveServerButton");
const copyInviteButton = $("copyInviteButton");
const messages = $("messages");
const dmFriendsList = $("dmFriendsList");
const dmConversationList = $("dmConversationList");
const dmMessages = $("dmMessages");
const viewGlyph = $("viewGlyph");
const viewTitle = $("viewTitle");
const connectionStatus = $("connectionStatus");
const messageForm = $("messageForm");
const messageInput = $("messageInput");
const sendButton = $("sendButton");
const dmMessageForm = $("dmMessageForm");
const dmMessageInput = $("dmMessageInput");
const dmSendButton = $("dmSendButton");
const toast = $("toast");
const channelPanel = $("channelPanel");
const headerProfileButton = $("headerProfileButton");

const viewMeta = {
  chat: { glyph: "#", title: "Start a server", status: "Offline" },
  dms: { glyph: "@", title: "Direct Messages", status: "Private chat" },
  friends: { glyph: "F", title: "Friends", status: "Search, requests, and blocks" },
  profile: { glyph: "P", title: "Profile", status: "Public identity" },
  settings: { glyph: "S", title: "Settings", status: "Account and preferences" },
};

async function api(path, options = {}) {
  const headers = {
    Accept: "application/json",
    ...(options.headers || {}),
  };

  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(options.body);
  }

  if (state.csrfToken && options.method && options.method !== "GET") {
    headers["X-CSRF-Token"] = state.csrfToken;
  }

  const response = await fetch(path, {
    credentials: "same-origin",
    ...options,
    headers,
  });

  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(payload.error || "Request failed.");
  }
  return payload;
}

function el(tag, className = "", text = "") {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

function clear(node) {
  node.replaceChildren();
}

function showToast(text) {
  toast.textContent = text;
  toast.classList.add("show");
  clearTimeout(showToast.timer);
  showToast.timer = setTimeout(() => toast.classList.remove("show"), 2400);
}

async function withButtonLoading(button, label, task) {
  const original = button.textContent;
  button.disabled = true;
  button.classList.add("is-loading");
  button.textContent = label;
  try {
    return await task();
  } finally {
    button.disabled = false;
    button.classList.remove("is-loading");
    button.textContent = original;
  }
}

function setHeader(title, status, glyph, stateName = "") {
  viewTitle.textContent = title;
  viewGlyph.textContent = glyph;
  connectionStatus.textContent = status;
  connectionStatus.dataset.state = stateName || status.toLowerCase();
}

function setConnectionStatus(text) {
  connectionStatus.textContent = text;
  connectionStatus.dataset.state = text.toLowerCase();
}

function initialFor(user) {
  return (user?.displayName || user?.username || "?").trim().charAt(0).toUpperCase() || "?";
}

function avatarNode(user, className = "avatar") {
  if (user?.avatarData) {
    const img = document.createElement("img");
    img.className = className;
    img.src = user.avatarData;
    img.alt = `${user.displayName || user.username} avatar`;
    return img;
  }
  const node = el("div", className, initialFor(user));
  return node;
}

function applyUserTheme() {
  document.body.dataset.theme = state.user?.theme || "system";
  document.body.classList.toggle("compact-mode", Boolean(state.user?.compactMode));
}

function renderHeaderProfile() {
  clear(headerProfileButton);
  if (!state.user) return;
  headerProfileButton.append(avatarNode(state.user, "chip-avatar"));
  const label = el("span", "", state.user.displayName || state.user.username);
  headerProfileButton.append(label);
}

function setAuthMode(mode) {
  state.authMode = mode;
  const signup = mode === "signup";
  authHeading.textContent = signup ? "Create your account" : "Welcome back";
  authSubmit.textContent = signup ? "Sign up" : "Log in";
  authMode.textContent = signup ? "Log in instead" : "Create an account";
  authPassword.autocomplete = signup ? "new-password" : "current-password";
  authError.textContent = "";
}

function showAuth() {
  stopEvents();
  state.user = null;
  state.csrfToken = null;
  state.servers = [];
  state.dms = [];
  state.currentServerId = null;
  state.currentChannelId = null;
  state.currentConversationId = null;
  state.messageIds.clear();
  state.dmMessageIds.clear();
  authView.classList.remove("hidden");
  appView.classList.add("hidden");
}

function showApp() {
  authView.classList.add("hidden");
  appView.classList.remove("hidden");
  applyUserTheme();
  renderHeaderProfile();
}

function currentServer() {
  return state.servers.find((server) => server.id === state.currentServerId) || null;
}

function currentChannel() {
  const server = currentServer();
  return server?.channels.find((channel) => channel.id === state.currentChannelId) || null;
}

function currentConversation() {
  return state.dms.find((conversation) => conversation.id === state.currentConversationId) || null;
}

function renderServerAvatar(server) {
  return avatarNode({ displayName: server?.name, username: server?.name, avatarData: server?.avatarData }, "server-avatar");
}

function setActiveView(view, options = {}) {
  const previousView = state.activeView;
  state.activeView = view;
  appView.dataset.view = view;
  document.querySelectorAll(".nav-button").forEach((button) => {
    button.classList.toggle("active", button.dataset.view === view);
  });
  document.querySelectorAll(".app-view").forEach((panel) => {
    panel.classList.toggle("active", panel.id === `${view}View`);
  });

  if (view === "chat") {
    const channel = currentChannel();
    if (channel) {
      setHeader(channel.name, connectionStatus.textContent || "Live", "#", connectionStatus.dataset.state || "live");
      if (previousView === "dms" || state.eventKind === "dm") {
        selectChannel(channel.id).catch((error) => showToast(error.message));
      }
    } else {
      setHeader("Start a server", "Offline", "#", "offline");
    }
    return;
  }

  const meta = viewMeta[view];
  setHeader(meta.title, meta.status, meta.glyph, view);
  if (view === "dms") {
    loadDms(options.preferredConversationId || state.currentConversationId).catch((error) => showToast(error.message));
    return;
  }
  if (view === "friends") loadFriends();
  if (view === "profile") renderProfileView();
  if (view === "settings") fillSettingsForms();
}

function renderServers() {
  clear(serverList);
  state.servers.forEach((server) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = `rail-button server-button ${server.id === state.currentServerId ? "active" : ""}`;
    button.title = server.name;
    button.append(renderServerAvatar(server));
    button.addEventListener("click", () => {
      setActiveView("chat");
      selectServer(server.id);
    });
    serverList.append(button);
  });
}

function renderChannels() {
  const server = currentServer();
  clear(channelList);

  if (!server) {
    serverName.textContent = "No server";
    clear(serverAvatarPreview);
    serverAvatarPreview.textContent = "?";
    serverOwnerControls.classList.add("hidden");
    leaveServerButton.disabled = true;
    copyInviteButton.textContent = "No invite";
    copyInviteButton.disabled = true;
    return;
  }

  serverName.textContent = server.name;
  clear(serverAvatarPreview);
  serverAvatarPreview.append(renderServerAvatar(server));
  serverOwnerControls.classList.toggle("hidden", server.ownerId !== state.user?.id);
  leaveServerButton.disabled = false;
  copyInviteButton.textContent = server.inviteCode;
  copyInviteButton.disabled = false;

  server.channels.forEach((channel) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = `channel-button ${channel.id === state.currentChannelId ? "active" : ""}`;
    button.textContent = `# ${channel.name}`;
    button.addEventListener("click", () => {
      setActiveView("chat");
      selectChannel(channel.id);
      channelPanel.classList.remove("open");
    });
    channelList.append(button);
  });
}

function renderEmptyChat(title, detail) {
  stopEvents();
  state.currentChannelId = null;
  state.messageIds.clear();
  setHeader(title, "Offline", "#", "offline");
  clear(messages);

  const empty = el("div", "empty-state");
  empty.append(el("h3", "", title), el("p", "", detail));
  messages.append(empty);

  messageInput.disabled = true;
  sendButton.disabled = true;
}

async function loadServers(preferredServerId = null) {
  const payload = await api("/api/servers");
  state.servers = payload.servers;

  if (preferredServerId && state.servers.some((server) => server.id === preferredServerId)) {
    state.currentServerId = preferredServerId;
  } else if (!state.servers.some((server) => server.id === state.currentServerId)) {
    state.currentServerId = state.servers[0]?.id || null;
  }

  renderServers();

  if (!state.currentServerId) {
    renderChannels();
    renderEmptyChat("OmniCore: Connect", "Create or join a server to begin.");
    return;
  }

  selectServer(state.currentServerId);
}

function selectServer(serverId) {
  state.currentServerId = serverId;
  const server = currentServer();
  const firstChannelId = server?.channels[0]?.id || null;

  if (!server?.channels.some((channel) => channel.id === state.currentChannelId)) {
    state.currentChannelId = firstChannelId;
  }

  renderServers();
  renderChannels();

  if (state.currentChannelId) {
    selectChannel(state.currentChannelId);
  } else {
    renderEmptyChat(server?.name || "No channel", "Create a text channel.");
  }
}

async function selectChannel(channelId) {
  stopEvents();
  state.currentChannelId = channelId;
  state.messageIds.clear();
  renderChannels();

  const channel = currentChannel();
  setHeader(channel ? channel.name : "Channel", "Loading", "#", "loading");
  messageInput.disabled = false;
  sendButton.disabled = false;
  clear(messages);
  messages.append(loadingState("Loading messages"));

  const payload = await api(`/api/channels/${channelId}/messages?limit=80`);
  clear(messages);
  if (payload.messages.length === 0) {
    const empty = el("div", "empty-state");
    empty.append(el("h3", "", `# ${channel?.name || "channel"}`), el("p", "", "No messages yet. Start the conversation."));
    messages.append(empty);
  } else {
    payload.messages.forEach((message) => appendMessage(message, false));
    scrollMessagesToBottom();
  }

  startEvents(channelId);
}

function loadingState(text) {
  const node = el("div", "loading-state");
  node.append(el("span", "loading-dot"), el("p", "", text));
  return node;
}

function startEvents(channelId) {
  state.eventKind = "channel";
  state.events = new EventSource(`/api/channels/${channelId}/events`);
  state.events.addEventListener("ready", () => {
    setConnectionStatus("Live");
  });
  state.events.addEventListener("message", (event) => {
    const message = JSON.parse(event.data);
    if (message.channelId === state.currentChannelId) {
      appendMessage(message, true);
    }
  });
  state.events.addEventListener("message_deleted", (event) => {
    const message = JSON.parse(event.data);
    updateDeletedMessage(message);
  });
  state.events.onerror = () => {
    setConnectionStatus("Reconnecting");
  };
}

function stopEvents() {
  if (state.events) {
    state.events.close();
    state.events = null;
  }
  state.eventKind = null;
}

function appendMessage(message, shouldScroll) {
  appendMessageTo(messages, state.messageIds, message, shouldScroll, "channel");
}

function appendDmMessage(message, shouldScroll) {
  appendMessageTo(dmMessages, state.dmMessageIds, message, shouldScroll, "dm");
}

function appendMessageTo(container, idSet, message, shouldScroll, kind) {
  if (idSet.has(message.id)) {
    if (message.isDeleted) {
      updateDeletedMessageIn(container, idSet, message, kind);
    }
    return;
  }
  idSet.add(message.id);

  const empty = container.querySelector(".empty-state");
  if (empty) empty.remove();
  const loading = container.querySelector(".loading-state");
  if (loading) loading.remove();

  const row = document.createElement("article");
  row.className = `message ${shouldScroll ? "message-new" : ""} ${message.isDeleted ? "message-deleted" : ""}`;
  row.dataset.messageId = String(message.id);

  row.append(avatarNode(message.user, "avatar"));

  const bubble = el("div", "message-bubble");
  const meta = el("div", "message-meta");
  const author = el("button", "message-author", message.user.displayName || message.user.username);
  author.type = "button";
  author.addEventListener("click", () => openPublicProfile(message.user.id));
  const time = document.createElement("time");
  time.className = "message-time";
  time.dateTime = message.createdAt;
  time.textContent = new Date(message.createdAt).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  meta.append(author, time);

  if (message.user.id === state.user?.id && !message.isDeleted) {
    const deleteButton = el("button", "message-delete", "Delete");
    deleteButton.type = "button";
    deleteButton.addEventListener("click", () => confirmDeleteMessage(message, kind));
    meta.append(deleteButton);
  }

  const content = el("p", "message-content", message.isDeleted ? "message deleted" : message.content);
  bubble.append(meta, content);
  row.append(bubble);
  container.append(row);

  if (shouldScroll || isNearBottom(container)) {
    scrollMessagesToBottom(container);
  }
}

function updateDeletedMessage(message) {
  updateDeletedMessageIn(messages, state.messageIds, message, "channel");
}

function updateDeletedDmMessage(message) {
  updateDeletedMessageIn(dmMessages, state.dmMessageIds, message, "dm");
}

function updateDeletedMessageIn(container, idSet, message, kind) {
  const row = container.querySelector(`[data-message-id="${message.id}"]`);
  if (!row) {
    if (kind === "dm") {
      appendDmMessage(message, true);
    } else {
      appendMessage(message, true);
    }
    return;
  }
  idSet.add(message.id);
  row.classList.add("message-deleted");
  const content = row.querySelector(".message-content");
  if (content) content.textContent = "message deleted";
  row.querySelector(".message-delete")?.remove();
}

async function confirmDeleteMessage(message, kind = "channel") {
  const place = kind === "dm" ? "conversation" : "channel";
  const ok = await askConfirm("Delete message?", `This will replace the message with a deleted state for everyone in the ${place}.`);
  if (!ok) return;
  const endpoint = kind === "dm" ? `/api/dm-messages/${message.id}/delete` : `/api/messages/${message.id}/delete`;
  const payload = await api(endpoint, { method: "POST" });
  if (kind === "dm") {
    updateDeletedDmMessage(payload.message);
  } else {
    updateDeletedMessage(payload.message);
  }
  showToast("Message deleted.");
}

function isNearBottom(container = messages) {
  return container.scrollHeight - container.scrollTop - container.clientHeight < 140;
}

function scrollMessagesToBottom(container = messages) {
  container.scrollTop = container.scrollHeight;
}

function renderEmptyDm(title = "Direct messages", detail = "Start a DM with a friend.") {
  stopEvents();
  state.currentConversationId = null;
  state.dmMessageIds.clear();
  clear(dmMessages);
  const empty = el("div", "empty-state");
  empty.append(el("h3", "", title), el("p", "", detail));
  dmMessages.append(empty);
  dmMessageInput.disabled = true;
  dmSendButton.disabled = true;
  setHeader(title, "Private chat", "@", "dms");
}

async function loadDms(preferredConversationId = null) {
  const dmPayload = await api("/api/dms");
  const friendsPayload = await api("/api/friends");
  state.dms = dmPayload.conversations;
  state.friends = friendsPayload;

  if (preferredConversationId && state.dms.some((conversation) => conversation.id === preferredConversationId)) {
    state.currentConversationId = preferredConversationId;
  } else if (!state.dms.some((conversation) => conversation.id === state.currentConversationId)) {
    state.currentConversationId = state.dms[0]?.id || null;
  }

  renderDmFriends();
  renderDms();

  if (!state.currentConversationId) {
    renderEmptyDm();
    return;
  }

  await selectDm(state.currentConversationId);
}

function renderDms() {
  clear(dmConversationList);
  if (state.dms.length === 0) {
    dmConversationList.append(emptyList("No recent conversations yet."));
    return;
  }

  state.dms.forEach((conversation) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = `conversation-button ${conversation.id === state.currentConversationId ? "active" : ""}`;
    button.append(avatarNode(conversation.user, "conversation-avatar"));

    const copy = el("span", "conversation-copy");
    copy.append(el("strong", "", conversation.user.displayName || conversation.user.username));
    copy.append(el("small", "", `@${conversation.user.username}${conversation.user.status ? ` - ${conversation.user.status}` : ""}`));
    button.append(copy);

    button.addEventListener("click", () => selectDm(conversation.id).catch((error) => showToast(error.message)));
    dmConversationList.append(button);
  });
}

function renderDmFriends() {
  clear(dmFriendsList);
  const filter = $("dmSearchInput").value.trim().toLowerCase();
  const friends = state.friends.friends.filter((friend) => {
    const label = `${friend.displayName || ""} ${friend.username || ""} ${friend.status || ""}`.toLowerCase();
    return !filter || label.includes(filter);
  });

  if (friends.length === 0) {
    dmFriendsList.append(emptyList(filter ? "No friends match that filter." : "No friends yet. Add someone from the Friends page first."));
    return;
  }

  friends.forEach((friend) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "conversation-button friend-entry";
    button.append(avatarNode(friend, "conversation-avatar"));

    const copy = el("span", "conversation-copy");
    copy.append(el("strong", "", friend.displayName || friend.username));
    copy.append(el("small", "", `@${friend.username}${friend.status ? ` - ${friend.status}` : ""}`));
    button.append(copy);
    button.addEventListener("click", () => startDmWithUser(friend.id).catch((error) => showToast(error.message)));
    dmFriendsList.append(button);
  });
}

async function selectDm(conversationId) {
  stopEvents();
  state.currentConversationId = conversationId;
  state.dmMessageIds.clear();
  renderDms();

  const conversation = currentConversation();
  if (!conversation) {
    renderEmptyDm();
    return;
  }

  setHeader(conversation.user.displayName || conversation.user.username, `@${conversation.user.username}`, "@", "loading");
  dmMessageInput.disabled = false;
  dmSendButton.disabled = false;
  clear(dmMessages);
  dmMessages.append(loadingState("Loading direct messages"));

  const payload = await api(`/api/dms/${conversationId}/messages?limit=80`);
  clear(dmMessages);
  if (payload.messages.length === 0) {
    const empty = el("div", "empty-state");
    empty.append(el("h3", "", conversation.user.displayName || conversation.user.username), el("p", "", "No messages yet. Say hello."));
    dmMessages.append(empty);
  } else {
    payload.messages.forEach((message) => appendDmMessage(message, false));
    scrollMessagesToBottom(dmMessages);
  }

  startDmEvents(conversationId);
}

function startDmEvents(conversationId) {
  state.eventKind = "dm";
  state.events = new EventSource(`/api/dms/${conversationId}/events`);
  state.events.addEventListener("ready", () => {
    setConnectionStatus("Live");
  });
  state.events.addEventListener("message", (event) => {
    const message = JSON.parse(event.data);
    if (message.conversationId === state.currentConversationId) {
      appendDmMessage(message, true);
    }
  });
  state.events.addEventListener("message_deleted", (event) => {
    const message = JSON.parse(event.data);
    updateDeletedDmMessage(message);
  });
  state.events.onerror = () => {
    setConnectionStatus("Reconnecting");
  };
}

async function searchDmUsers() {
  renderDmFriends();
}

async function startDmWithUser(userId) {
  const payload = await api("/api/dms/start", {
    method: "POST",
    body: { userId },
  });
  state.currentConversationId = payload.conversation.id;
  closeProfileModal();
  setActiveView("dms", { preferredConversationId: payload.conversation.id });
  showToast("Direct message opened.");
}

function personCard(user, actions = []) {
  const card = el("article", "person-card");
  card.append(avatarNode(user, "person-avatar"));
  const copy = el("div", "person-copy");
  copy.append(el("h4", "", user.displayName || user.username));
  copy.append(el("p", "", `@${user.username}${user.status ? ` - ${user.status}` : ""}`));
  card.append(copy);
  const actionWrap = el("div", "person-actions");
  actions.forEach((action) => {
    const button = el("button", action.className || "small-button", action.label);
    button.type = "button";
    button.addEventListener("click", action.onClick);
    actionWrap.append(button);
  });
  card.append(actionWrap);
  return card;
}

function emptyList(text) {
  const node = el("div", "mini-empty", text);
  return node;
}

async function loadFriends() {
  const payload = await api("/api/friends");
  state.friends = payload;
  renderFriends();
}

function renderFriends() {
  const friendsList = $("friendsList");
  const incoming = $("incomingRequests");
  const outgoing = $("outgoingRequests");
  const blocked = $("blockedUsers");
  [friendsList, incoming, outgoing, blocked].forEach(clear);

  if (state.friends.friends.length === 0) {
    friendsList.append(emptyList("No friends yet. Search for someone to add."));
  } else {
    state.friends.friends.forEach((friend) => {
      friendsList.append(personCard(friend, [
        { label: "Message", onClick: () => startDmWithUser(friend.id) },
        { label: "View", onClick: () => openPublicProfile(friend.id) },
        { label: "Remove", className: "small-button muted-button", onClick: () => friendAction(friend.id, "remove") },
        { label: "Block", className: "danger-button compact", onClick: () => friendAction(friend.id, "block", true) },
      ]));
    });
  }

  if (state.friends.incoming.length === 0) {
    incoming.append(emptyList("No incoming requests."));
  } else {
    state.friends.incoming.forEach((request) => {
      incoming.append(personCard(request.user, [
        { label: "Accept", onClick: () => requestAction(request.id, "accept") },
        { label: "Decline", className: "small-button muted-button", onClick: () => requestAction(request.id, "decline") },
        { label: "View", onClick: () => openPublicProfile(request.user.id) },
      ]));
    });
  }

  if (state.friends.outgoing.length === 0) {
    outgoing.append(emptyList("No outgoing requests."));
  } else {
    state.friends.outgoing.forEach((request) => {
      outgoing.append(personCard(request.user, [
        { label: "Cancel", className: "small-button muted-button", onClick: () => requestAction(request.id, "cancel") },
        { label: "View", onClick: () => openPublicProfile(request.user.id) },
      ]));
    });
  }

  const blockedTitle = el("p", "list-label", "Blocked");
  blocked.append(blockedTitle);
  if (state.friends.blocked.length === 0) {
    blocked.append(emptyList("No blocked users."));
  } else {
    state.friends.blocked.forEach((user) => {
      blocked.append(personCard(user, [
        { label: "Unblock", onClick: () => friendAction(user.id, "unblock") },
      ]));
    });
  }
}

async function requestAction(requestId, action) {
  const payload = await api(`/api/friends/requests/${requestId}/${action}`, { method: "POST" });
  showToast(payload.message || "Updated.");
  await loadFriends();
  if (state.activeView === "dms") {
    await loadDms(state.currentConversationId);
  }
}

async function friendAction(userId, action, confirm = false) {
  if (confirm) {
    const ok = await askConfirm("Block user?", "Blocking removes the friendship and prevents friend requests between you.");
    if (!ok) return;
  }
  const payload = await api(`/api/friends/${userId}/${action}`, { method: "POST" });
  showToast(payload.message || "Updated.");
  await loadFriends();
  if ($("userSearchInput").value.trim().length >= 2) {
    await searchUsers();
  }
  if ($("dmSearchInput").value.trim().length >= 2) {
    await searchDmUsers();
  } else if (state.activeView === "dms") {
    await loadDms(state.currentConversationId);
  }
}

async function searchUsers() {
  const container = $("userSearchResults");
  const q = $("userSearchInput").value.trim();
  clear(container);
  if (q.length < 2) {
    container.append(emptyList("Type at least two characters."));
    return;
  }
  container.append(loadingState("Searching"));
  const payload = await api(`/api/users/search?q=${encodeURIComponent(q)}`);
  clear(container);
  if (payload.users.length === 0) {
    container.append(emptyList("No users found."));
    return;
  }
  payload.users.forEach((user) => {
    const actions = [{ label: "View", onClick: () => openPublicProfile(user.id) }];
    if (user.relationship === "none") actions.unshift({ label: "Add", onClick: () => friendAction(user.id, "request") });
    if (user.relationship === "outgoing_request") actions.unshift({ label: "Pending", className: "small-button muted-button", onClick: () => showToast("Friend request already sent.") });
    if (user.relationship === "incoming_request") actions.unshift({ label: "Accept", onClick: () => friendAction(user.id, "request") });
    if (user.relationship === "friend") actions.unshift({ label: "Message", onClick: () => startDmWithUser(user.id) });
    container.append(personCard(user, actions));
  });
}

async function openPublicProfile(userId) {
  const payload = await api(`/api/users/${userId}/profile`);
  const profile = payload.profile;
  const content = $("publicProfileContent");
  clear(content);
  const header = el("div", "public-profile");
  header.append(avatarNode(profile, "large-avatar"));
  const copy = el("div");
  copy.append(el("h2", "", profile.displayName || profile.username));
  copy.append(el("p", "muted-copy", `@${profile.username}`));
  if (profile.status) copy.append(el("p", "status-pill", profile.status));
  if (profile.bio) copy.append(el("p", "", profile.bio));
  header.append(copy);
  content.append(header);
  const actions = el("div", "modal-actions");
  if (profile.relationship === "none") {
    const add = el("button", "primary-button", "Send friend request");
    add.type = "button";
    add.addEventListener("click", async () => {
      await friendAction(profile.id, "request");
      closeProfileModal();
    });
    actions.append(add);
  }
  if (profile.relationship === "friend") {
    const message = el("button", "primary-button", "Message");
    message.type = "button";
    message.addEventListener("click", () => startDmWithUser(profile.id));
    actions.append(message);
    actions.append(el("span", "status-pill", "Friend"));
  }
  content.append(actions);
  $("profileModal").classList.remove("hidden");
}

function closeProfileModal() {
  $("profileModal").classList.add("hidden");
}

function renderProfileView() {
  fillProfileForms();
  const preview = $("profilePreview");
  clear(preview);
  preview.append(avatarNode({ ...state.user, avatarData: state.profileAvatarDraft || state.user.avatarData }, "large-avatar"));
  preview.append(el("h2", "", state.user.displayName || state.user.username));
  preview.append(el("p", "muted-copy", `@${state.user.username}`));
  if (state.user.status) preview.append(el("p", "status-pill", state.user.status));
  preview.append(el("p", "", state.user.bio || "Your bio will appear here."));
}

function fillProfileForms() {
  if (!state.user) return;
  $("profileDisplayName").value = state.user.displayName || state.user.username;
  $("profileUsername").value = state.user.username;
  $("profileStatus").value = state.user.status || "";
  $("profileBio").value = state.user.bio || "";
}

function fillSettingsForms() {
  if (!state.user) return;
  $("accountUsername").value = state.user.username;
  $("accountEmail").value = state.user.email || "";
  $("privacyProfilePublic").checked = state.user.profilePublic;
  $("privacyFriendRequests").checked = state.user.allowFriendRequests;
  $("notificationsEnabled").checked = state.user.notificationsEnabled;
  $("appearanceTheme").value = state.user.theme || "system";
  $("appearanceCompact").checked = state.user.compactMode;
}

function currentPreferencesPayload() {
  return {
    theme: $("appearanceTheme").value,
    profilePublic: $("privacyProfilePublic").checked,
    allowFriendRequests: $("privacyFriendRequests").checked,
    notificationsEnabled: $("notificationsEnabled").checked,
    compactMode: $("appearanceCompact").checked,
  };
}

async function savePreferences(button) {
  await withButtonLoading(button, "Saving", async () => {
    const payload = await api("/api/me/preferences", {
      method: "POST",
      body: currentPreferencesPayload(),
    });
    state.user = payload.user;
    applyUserTheme();
    renderHeaderProfile();
    showToast(payload.message || "Preferences saved.");
  });
}

function avatarByteLength(value) {
  return new TextEncoder().encode(value).length;
}

function fileToDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(new Error("Could not read that image."));
    reader.readAsDataURL(file);
  });
}

function clampAvatarEditor() {
  const editor = state.avatarEditor;
  if (!editor?.image) return;
  const size = $("avatarCropCanvas").width;
  const width = editor.image.width * editor.scale;
  const height = editor.image.height * editor.scale;

  editor.offsetX = width <= size ? (size - width) / 2 : Math.min(0, Math.max(size - width, editor.offsetX));
  editor.offsetY = height <= size ? (size - height) / 2 : Math.min(0, Math.max(size - height, editor.offsetY));
}

function drawAvatarEditor() {
  const editor = state.avatarEditor;
  const canvas = $("avatarCropCanvas");
  const context = canvas.getContext("2d");
  const size = canvas.width;

  context.clearRect(0, 0, size, size);
  context.fillStyle = "#0d1424";
  context.fillRect(0, 0, size, size);

  if (!editor?.image) return;
  context.imageSmoothingEnabled = true;
  context.imageSmoothingQuality = "high";
  context.drawImage(
    editor.image,
    editor.offsetX,
    editor.offsetY,
    editor.image.width * editor.scale,
    editor.image.height * editor.scale,
  );

  context.strokeStyle = "rgba(255, 255, 255, 0.42)";
  context.lineWidth = 2;
  context.strokeRect(1, 1, size - 2, size - 2);
}

function setAvatarEditorZoom(zoom) {
  const editor = state.avatarEditor;
  if (!editor?.image) return;
  const size = $("avatarCropCanvas").width;
  const oldScale = editor.scale;
  const focalX = (size / 2 - editor.offsetX) / oldScale;
  const focalY = (size / 2 - editor.offsetY) / oldScale;

  editor.zoom = Number(zoom);
  editor.scale = editor.minScale * editor.zoom;
  editor.offsetX = size / 2 - focalX * editor.scale;
  editor.offsetY = size / 2 - focalY * editor.scale;
  clampAvatarEditor();
  drawAvatarEditor();
}

function closeAvatarEditor(result = null) {
  const editor = state.avatarEditor;
  $("avatarEditorModal").classList.add("hidden");
  $("avatarCropCanvas").classList.remove("is-dragging");
  state.avatarEditor = null;
  if (editor?.resolve) editor.resolve(result);
}

function encodeAvatarCanvas(canvas) {
  let dataUrl = canvas.toDataURL("image/webp", 0.9);
  if (!dataUrl.startsWith("data:image/webp")) {
    dataUrl = canvas.toDataURL("image/jpeg", 0.88);
  }
  if (avatarByteLength(dataUrl) > AVATAR_MAX_BYTES) {
    dataUrl = canvas.toDataURL("image/jpeg", 0.76);
  }
  if (avatarByteLength(dataUrl) > AVATAR_MAX_BYTES) {
    throw new Error("Cropped profile picture is still above 5 MB.");
  }
  return dataUrl;
}

function applyAvatarEditor() {
  const editor = state.avatarEditor;
  if (!editor?.image) return;
  const previewSize = $("avatarCropCanvas").width;
  const output = document.createElement("canvas");
  output.width = AVATAR_OUTPUT_SIZE;
  output.height = AVATAR_OUTPUT_SIZE;
  const context = output.getContext("2d");
  const ratio = AVATAR_OUTPUT_SIZE / previewSize;

  context.fillStyle = "#0d1424";
  context.fillRect(0, 0, AVATAR_OUTPUT_SIZE, AVATAR_OUTPUT_SIZE);
  context.imageSmoothingEnabled = true;
  context.imageSmoothingQuality = "high";
  context.drawImage(
    editor.image,
    editor.offsetX * ratio,
    editor.offsetY * ratio,
    editor.image.width * editor.scale * ratio,
    editor.image.height * editor.scale * ratio,
  );

  closeAvatarEditor(encodeAvatarCanvas(output));
}

function openAvatarEditor(dataUrl) {
  return new Promise((resolve, reject) => {
    const image = new Image();
    image.onload = () => {
      const canvas = $("avatarCropCanvas");
      const size = canvas.width;
      const minScale = Math.max(size / image.width, size / image.height);
      state.avatarEditor = {
        image,
        minScale,
        zoom: 1,
        scale: minScale,
        offsetX: (size - image.width * minScale) / 2,
        offsetY: (size - image.height * minScale) / 2,
        dragging: false,
        pointerId: null,
        dragStartX: 0,
        dragStartY: 0,
        startOffsetX: 0,
        startOffsetY: 0,
        resolve,
      };
      $("avatarZoomInput").value = "1";
      clampAvatarEditor();
      drawAvatarEditor();
      $("avatarEditorModal").classList.remove("hidden");
    };
    image.onerror = () => reject(new Error("Could not load that image."));
    image.src = dataUrl;
  });
}

function avatarCanvasPoint(event) {
  const canvas = $("avatarCropCanvas");
  const rect = canvas.getBoundingClientRect();
  return {
    x: (event.clientX - rect.left) * (canvas.width / rect.width),
    y: (event.clientY - rect.top) * (canvas.height / rect.height),
  };
}

async function readAvatarInput(input) {
  const file = input.files?.[0];
  if (!file) return null;
  const allowedTypes = new Set(["image/png", "image/jpeg", "image/webp", "image/gif"]);
  if (file.type && !allowedTypes.has(file.type)) {
    throw new Error("Choose a PNG, JPEG, WebP, or GIF image.");
  }
  if (file.size > AVATAR_MAX_BYTES) {
    throw new Error("Choose an image under 5 MB.");
  }
  const dataUrl = await fileToDataUrl(file);
  return openAvatarEditor(dataUrl);
}

function showOnboarding() {
  state.onboardingStep = 0;
  $("onboardingDisplayName").value = state.user.displayName || state.user.username;
  $("onboardingUsername").value = state.user.username;
  $("onboardingStatus").value = state.user.status || "";
  $("onboardingBio").value = state.user.bio || "";
  $("onboardingTheme").value = state.user.theme === "system" ? "midnight" : state.user.theme;
  updateOnboardingStep();
  $("onboardingModal").classList.remove("hidden");
}

function updateOnboardingStep() {
  document.querySelectorAll(".onboarding-step").forEach((step) => {
    step.classList.toggle("active", Number(step.dataset.step) === state.onboardingStep);
  });
  $("onboardingProgress").style.width = `${((state.onboardingStep + 1) / 3) * 100}%`;
  $("onboardingBack").disabled = state.onboardingStep === 0;
  $("onboardingNext").textContent = state.onboardingStep === 2 ? "Finish setup" : "Next";
  const preview = $("onboardingAvatarPreview");
  clear(preview);
  preview.append(avatarNode({ ...state.user, avatarData: state.onboardingAvatarDraft || state.user.avatarData }, "large-avatar"));
}

async function finishOnboarding(button) {
  await withButtonLoading(button, "Saving", async () => {
    const payload = await api("/api/me/onboarding", {
      method: "POST",
      body: {
        username: $("onboardingUsername").value,
        displayName: $("onboardingDisplayName").value,
        status: $("onboardingStatus").value,
        bio: $("onboardingBio").value,
        theme: $("onboardingTheme").value,
        avatarData: state.onboardingAvatarDraft || state.user.avatarData || "",
      },
    });
    state.user = payload.user;
    state.onboardingAvatarDraft = null;
    $("onboardingModal").classList.add("hidden");
    applyUserTheme();
    renderHeaderProfile();
    renderProfileView();
    showToast("Welcome to OmniCore: Connect.");
  });
}

function askConfirm(title, text) {
  $("confirmTitle").textContent = title;
  $("confirmText").textContent = text;
  $("confirmModal").classList.remove("hidden");
  return new Promise((resolve) => {
    state.pendingConfirm = resolve;
  });
}

function resolveConfirm(value) {
  $("confirmModal").classList.add("hidden");
  if (state.pendingConfirm) {
    state.pendingConfirm(value);
    state.pendingConfirm = null;
  }
}

authMode.addEventListener("click", () => {
  setAuthMode(state.authMode === "login" ? "signup" : "login");
});

authForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  authError.textContent = "";
  await withButtonLoading(authSubmit, state.authMode === "login" ? "Logging in" : "Creating", async () => {
    const payload = await api(state.authMode === "login" ? "/api/login" : "/api/signup", {
      method: "POST",
      body: {
        username: authUsername.value,
        password: authPassword.value,
      },
    });
    state.user = payload.user;
    state.csrfToken = payload.csrfToken;
    authPassword.value = "";
    showApp();
    await loadServers();
    fillSettingsForms();
    renderProfileView();
    if (!state.user.onboardingCompleted) showOnboarding();
  }).catch((error) => {
    authError.textContent = error.message;
  });
});

document.querySelectorAll(".nav-button").forEach((button) => {
  button.addEventListener("click", () => setActiveView(button.dataset.view));
});

$("logoutButton").addEventListener("click", async () => {
  await api("/api/logout", { method: "POST" }).catch(() => {});
  showAuth();
});

headerProfileButton.addEventListener("click", () => setActiveView("profile"));

$("createServerIcon").addEventListener("click", () => {
  setActiveView("chat");
  $("serverNameInput").focus();
  channelPanel.classList.add("open");
});

$("createServerForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const input = $("serverNameInput");
  try {
    const payload = await api("/api/servers", {
      method: "POST",
      body: { name: input.value },
    });
    input.value = "";
    await loadServers(payload.server.id);
    showToast("Server created.");
  } catch (error) {
    showToast(error.message);
  }
});

$("joinServerForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const input = $("inviteCodeInput");
  try {
    const payload = await api("/api/servers/join", {
      method: "POST",
      body: { inviteCode: input.value },
    });
    input.value = "";
    await loadServers(payload.server.id);
    showToast("Joined server.");
  } catch (error) {
    showToast(error.message);
  }
});

$("createChannelForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const server = currentServer();
  if (!server) return;
  const input = $("channelNameInput");
  try {
    const payload = await api(`/api/servers/${server.id}/channels`, {
      method: "POST",
      body: { name: input.value },
    });
    input.value = "";
    await loadServers(server.id);
    state.currentChannelId = payload.channel.id;
    selectChannel(payload.channel.id);
  } catch (error) {
    showToast(error.message);
  }
});

copyInviteButton.addEventListener("click", async () => {
  const server = currentServer();
  if (!server) return;
  try {
    await navigator.clipboard.writeText(server.inviteCode);
    showToast("Invite copied.");
  } catch {
    showToast(server.inviteCode);
  }
});

serverAvatarButton.addEventListener("click", () => {
  const server = currentServer();
  if (!server || server.ownerId !== state.user?.id) {
    showToast("Only the server owner can change the image.");
    return;
  }
  serverAvatarInput.click();
});

serverAvatarInput.addEventListener("change", async (event) => {
  const server = currentServer();
  if (!server || server.ownerId !== state.user?.id) return;
  try {
    const avatarData = await readAvatarInput(event.target);
    if (!avatarData) return;
    const payload = await api(`/api/servers/${server.id}/avatar`, {
      method: "POST",
      body: { avatarData },
    });
    state.servers = state.servers.map((item) => (item.id === payload.server.id ? payload.server : item));
    renderServers();
    renderChannels();
    showToast(payload.message || "Server image updated.");
  } catch (error) {
    showToast(error.message);
  } finally {
    event.target.value = "";
  }
});

leaveServerButton.addEventListener("click", async () => {
  const server = currentServer();
  if (!server) return;
  const ownerLeaving = server.ownerId === state.user?.id;
  const text = ownerLeaving
    ? "If other members are present, ownership moves to the oldest member. If nobody else is in the server, it will be deleted."
    : `You will leave ${server.name} and lose access to its channels.`;
  const ok = await askConfirm("Leave server?", text);
  if (!ok) return;
  try {
    await withButtonLoading(leaveServerButton, "Leaving", async () => {
      const payload = await api(`/api/servers/${server.id}/leave`, { method: "POST" });
      state.currentServerId = null;
      state.currentChannelId = null;
      channelPanel.classList.remove("open");
      await loadServers();
      showToast(payload.message || "Left server.");
    });
  } catch (error) {
    showToast(error.message);
  }
});

$("toggleChannelsButton").addEventListener("click", () => {
  channelPanel.classList.toggle("open");
});

messageForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const content = messageInput.value.trim();
  if (!content || !state.currentChannelId) return;
  messageInput.value = "";
  messageInput.style.height = "";
  try {
    const payload = await api(`/api/channels/${state.currentChannelId}/messages`, {
      method: "POST",
      body: { content },
    });
    appendMessage(payload.message, true);
  } catch (error) {
    messageInput.value = content;
    showToast(error.message);
  }
});

messageInput.addEventListener("input", () => {
  messageInput.style.height = "";
  messageInput.style.height = `${Math.min(messageInput.scrollHeight, 160)}px`;
});

messageInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    messageForm.requestSubmit();
  }
});

dmMessageForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const content = dmMessageInput.value.trim();
  if (!content || !state.currentConversationId) return;
  dmMessageInput.value = "";
  dmMessageInput.style.height = "";
  try {
    const payload = await api(`/api/dms/${state.currentConversationId}/messages`, {
      method: "POST",
      body: { content },
    });
    appendDmMessage(payload.message, true);
    const conversation = currentConversation();
    if (conversation) {
      conversation.lastMessageAt = payload.message.createdAt;
      state.dms.sort((a, b) => new Date(b.lastMessageAt) - new Date(a.lastMessageAt));
      renderDms();
    }
  } catch (error) {
    dmMessageInput.value = content;
    showToast(error.message);
  }
});

dmMessageInput.addEventListener("input", () => {
  dmMessageInput.style.height = "";
  dmMessageInput.style.height = `${Math.min(dmMessageInput.scrollHeight, 160)}px`;
});

dmMessageInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    dmMessageForm.requestSubmit();
  }
});

$("dmSearchForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await searchDmUsers();
  } catch (error) {
    showToast(error.message);
  }
});

$("dmSearchInput").addEventListener("input", () => {
  renderDmFriends();
});

$("refreshDmsButton").addEventListener("click", () => loadDms(state.currentConversationId).catch((error) => showToast(error.message)));

$("userSearchForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await searchUsers();
  } catch (error) {
    showToast(error.message);
  }
});

$("refreshFriendsButton").addEventListener("click", () => loadFriends().catch((error) => showToast(error.message)));

$("profileAvatarInput").addEventListener("change", async (event) => {
  try {
    const avatarData = await readAvatarInput(event.target);
    if (avatarData) {
      state.profileAvatarDraft = avatarData;
      renderProfileView();
    }
  } catch (error) {
    showToast(error.message);
  } finally {
    event.target.value = "";
  }
});

$("profileForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.submitter;
  try {
    await withButtonLoading(button, "Saving", async () => {
      const payload = await api("/api/me/profile", {
        method: "POST",
        body: {
          displayName: $("profileDisplayName").value,
          username: $("profileUsername").value,
          status: $("profileStatus").value,
          bio: $("profileBio").value,
          avatarData: state.profileAvatarDraft || state.user.avatarData || "",
        },
      });
      state.user = payload.user;
      state.profileAvatarDraft = null;
      applyUserTheme();
      renderHeaderProfile();
      renderProfileView();
      fillSettingsForms();
      showToast("Profile saved.");
    });
  } catch (error) {
    showToast(error.message);
  }
});

document.querySelectorAll(".settings-tab").forEach((tab) => {
  tab.addEventListener("click", () => {
    document.querySelectorAll(".settings-tab").forEach((item) => item.classList.toggle("active", item === tab));
    document.querySelectorAll(".settings-section").forEach((section) => {
      section.classList.toggle("active", section.dataset.settingsPanel === tab.dataset.settings);
    });
  });
});

$("accountForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.submitter;
  try {
    await withButtonLoading(button, "Saving", async () => {
      const payload = await api("/api/me/account", {
        method: "POST",
        body: {
          username: $("accountUsername").value,
          email: $("accountEmail").value,
        },
      });
      state.user = payload.user;
      renderHeaderProfile();
      fillProfileForms();
      showToast(payload.message);
    });
  } catch (error) {
    showToast(error.message);
  }
});

["privacyForm", "notificationsForm", "appearanceForm"].forEach((id) => {
  $(id).addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      await savePreferences(event.submitter);
    } catch (error) {
      showToast(error.message);
    }
  });
});

$("passwordForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.submitter;
  try {
    await withButtonLoading(button, "Changing", async () => {
      const payload = await api("/api/me/password", {
        method: "POST",
        body: {
          currentPassword: $("currentPassword").value,
          newPassword: $("newPassword").value,
        },
      });
      $("currentPassword").value = "";
      $("newPassword").value = "";
      showToast(payload.message);
    });
  } catch (error) {
    showToast(error.message);
  }
});

$("deleteAccountForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const ok = await askConfirm("Delete account?", "This permanently deletes your account and local server data connected to it.");
  if (!ok) return;
  try {
    await api("/api/me/delete", {
      method: "POST",
      body: {
        password: $("deletePassword").value,
        confirm: $("deleteConfirm").value,
      },
    });
    showAuth();
    showToast("Account deleted.");
  } catch (error) {
    showToast(error.message);
  }
});

$("onboardingAvatarInput").addEventListener("change", async (event) => {
  try {
    const avatarData = await readAvatarInput(event.target);
    if (avatarData) {
      state.onboardingAvatarDraft = avatarData;
      updateOnboardingStep();
    }
  } catch (error) {
    showToast(error.message);
  } finally {
    event.target.value = "";
  }
});

$("onboardingBack").addEventListener("click", () => {
  state.onboardingStep = Math.max(0, state.onboardingStep - 1);
  updateOnboardingStep();
});

$("onboardingNext").addEventListener("click", async (event) => {
  if (state.onboardingStep < 2) {
    state.onboardingStep += 1;
    updateOnboardingStep();
    return;
  }
  try {
    await finishOnboarding(event.currentTarget);
  } catch (error) {
    showToast(error.message);
  }
});

$("closeProfileModal").addEventListener("click", closeProfileModal);
$("profileModal").addEventListener("click", (event) => {
  if (event.target.id === "profileModal") closeProfileModal();
});

$("avatarZoomInput").addEventListener("input", (event) => {
  setAvatarEditorZoom(event.target.value);
});

$("avatarEditorClose").addEventListener("click", () => closeAvatarEditor(null));
$("avatarEditorCancel").addEventListener("click", () => closeAvatarEditor(null));
$("avatarEditorApply").addEventListener("click", () => {
  try {
    applyAvatarEditor();
  } catch (error) {
    showToast(error.message);
  }
});

$("avatarEditorModal").addEventListener("click", (event) => {
  if (event.target.id === "avatarEditorModal") closeAvatarEditor(null);
});

$("avatarCropCanvas").addEventListener("pointerdown", (event) => {
  const editor = state.avatarEditor;
  if (!editor?.image) return;
  const point = avatarCanvasPoint(event);
  editor.dragging = true;
  editor.pointerId = event.pointerId;
  editor.dragStartX = point.x;
  editor.dragStartY = point.y;
  editor.startOffsetX = editor.offsetX;
  editor.startOffsetY = editor.offsetY;
  event.currentTarget.setPointerCapture(event.pointerId);
  event.currentTarget.classList.add("is-dragging");
});

$("avatarCropCanvas").addEventListener("pointermove", (event) => {
  const editor = state.avatarEditor;
  if (!editor?.dragging || editor.pointerId !== event.pointerId) return;
  const point = avatarCanvasPoint(event);
  editor.offsetX = editor.startOffsetX + point.x - editor.dragStartX;
  editor.offsetY = editor.startOffsetY + point.y - editor.dragStartY;
  clampAvatarEditor();
  drawAvatarEditor();
});

["pointerup", "pointercancel", "lostpointercapture"].forEach((eventName) => {
  $("avatarCropCanvas").addEventListener(eventName, (event) => {
    const editor = state.avatarEditor;
    if (!editor || (editor.pointerId !== null && event.pointerId !== undefined && editor.pointerId !== event.pointerId)) return;
    editor.dragging = false;
    editor.pointerId = null;
    event.currentTarget.classList.remove("is-dragging");
  });
});

$("confirmCancel").addEventListener("click", () => resolveConfirm(false));
$("confirmAction").addEventListener("click", () => resolveConfirm(true));

async function boot() {
  setAuthMode("login");
  try {
    const payload = await api("/api/session");
    if (!payload.user) {
      showAuth();
      return;
    }
    state.user = payload.user;
    state.csrfToken = payload.csrfToken;
    showApp();
    await loadServers();
    fillSettingsForms();
    renderProfileView();
    if (!state.user.onboardingCompleted) showOnboarding();
  } catch {
    showAuth();
  }
}

boot();
