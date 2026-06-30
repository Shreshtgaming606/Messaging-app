import http.client
import email.message
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

import app


class ApiTestCase(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        app.DATA_DIR = Path(self.tempdir.name)
        app.DB_PATH = Path(self.tempdir.name) / "test.sqlite3"
        with app.rate_limit_lock:
            app.rate_limit.clear()
        app.init_db()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), app.AppHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.host, self.port = self.server.server_address
        self.cookie = None
        self.csrf = None

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.tempdir.cleanup()

    def request(self, method, path, body=None, auth=True, expected=200):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=5)
        headers = {"Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
            payload = json.dumps(body).encode("utf-8")
        else:
            payload = None
        if auth and self.cookie:
            headers["Cookie"] = self.cookie
        if auth and self.csrf and method != "GET":
            headers["X-CSRF-Token"] = self.csrf
        conn.request(method, path, body=payload, headers=headers)
        response = conn.getresponse()
        data = response.read()
        parsed = json.loads(data.decode("utf-8")) if data else {}
        set_cookie = response.getheader("Set-Cookie")
        if set_cookie:
            self.cookie = set_cookie.split(";", 1)[0]
        conn.close()
        self.assertEqual(response.status, expected, parsed)
        return parsed

    def signup(self, username="alex", password="password123"):
        payload = self.request(
            "POST",
            "/api/signup",
            {"username": username, "password": password},
            auth=False,
            expected=201,
        )
        self.csrf = payload["csrfToken"]
        return payload

    def test_password_hash_roundtrip(self):
        password_hash = app.hash_password("good-password")
        self.assertTrue(app.verify_password("good-password", password_hash))
        self.assertFalse(app.verify_password("bad-password", password_hash))

    def test_avatar_limit_allows_five_megabytes(self):
        prefix = "data:image/png;base64,"
        larger_than_old_limit = prefix + ("A" * 300_000)
        self.assertEqual(app.normalize_avatar(larger_than_old_limit), larger_than_old_limit)

        oversized = prefix + ("A" * (app.MAX_AVATAR_BYTES - len(prefix) + 1))
        with self.assertRaises(app.HttpError) as error:
            app.normalize_avatar(oversized)
        self.assertEqual(error.exception.status, 400)

    def test_cookie_secure_auto_uses_proxy_headers(self):
        original_mode = app.COOKIE_SECURE_MODE
        try:
            app.COOKIE_SECURE_MODE = "auto"
            headers = email.message.Message()
            self.assertFalse(app.should_secure_cookie(headers))

            headers["X-Forwarded-Proto"] = "https"
            self.assertTrue(app.should_secure_cookie(headers))
        finally:
            app.COOKIE_SECURE_MODE = original_mode

    def test_cookie_secure_can_be_forced_off(self):
        original_mode = app.COOKIE_SECURE_MODE
        try:
            app.COOKIE_SECURE_MODE = "false"
            headers = email.message.Message()
            headers["X-Forwarded-Proto"] = "https"
            self.assertFalse(app.should_secure_cookie(headers))
        finally:
            app.COOKIE_SECURE_MODE = original_mode

    def test_signup_create_server_and_message_history(self):
        self.signup()
        server_payload = self.request("POST", "/api/servers", {"name": "Lab"}, expected=201)
        server = server_payload["server"]
        self.assertEqual(server["channels"][0]["name"], "general")

        message_payload = self.request(
            "POST",
            f"/api/channels/{server['channels'][0]['id']}/messages",
            {"content": "hello from the test"},
            expected=201,
        )
        self.assertEqual(message_payload["message"]["content"], "hello from the test")

        history = self.request("GET", f"/api/channels/{server['channels'][0]['id']}/messages")
        self.assertEqual(len(history["messages"]), 1)
        self.assertEqual(history["messages"][0]["user"]["username"], "alex")

    def test_csrf_required_for_mutation(self):
        self.signup()
        self.csrf = "wrong-token"
        self.request("POST", "/api/servers", {"name": "Nope"}, expected=403)

    def test_duplicate_username_rejected(self):
        self.signup()
        self.cookie = None
        self.csrf = None
        self.request(
            "POST",
            "/api/signup",
            {"username": "Alex", "password": "password123"},
            auth=False,
            expected=409,
        )

    def test_profile_update_friend_request_and_accept(self):
        self.signup("alex", "password123")
        alex_cookie, alex_csrf = self.cookie, self.csrf

        self.cookie = None
        self.csrf = None
        blair = self.signup("blair", "password123")
        blair_cookie, blair_csrf = self.cookie, self.csrf

        profile = self.request(
            "POST",
            "/api/me/profile",
            {
                "username": "blair",
                "displayName": "Blair Prime",
                "status": "online",
                "bio": "Testing profiles",
                "avatarData": "",
            },
        )
        self.assertEqual(profile["user"]["displayName"], "Blair Prime")

        self.cookie, self.csrf = alex_cookie, alex_csrf
        search = self.request("GET", "/api/users/search?q=blair")
        self.assertEqual(search["users"][0]["username"], "blair")
        self.request("POST", f"/api/friends/{blair['user']['id']}/request", expected=201)

        self.cookie, self.csrf = blair_cookie, blair_csrf
        friends = self.request("GET", "/api/friends")
        self.assertEqual(len(friends["incoming"]), 1)
        self.request("POST", f"/api/friends/requests/{friends['incoming'][0]['id']}/accept")
        accepted = self.request("GET", "/api/friends")
        self.assertEqual(accepted["friends"][0]["username"], "alex")

    def test_message_delete_soft_deletes_history(self):
        self.signup()
        server_payload = self.request("POST", "/api/servers", {"name": "Lab"}, expected=201)
        channel_id = server_payload["server"]["channels"][0]["id"]
        message_payload = self.request(
            "POST",
            f"/api/channels/{channel_id}/messages",
            {"content": "delete me"},
            expected=201,
        )

        deleted = self.request("POST", f"/api/messages/{message_payload['message']['id']}/delete")
        self.assertTrue(deleted["message"]["isDeleted"])
        self.assertEqual(deleted["message"]["content"], "")

        history = self.request("GET", f"/api/channels/{channel_id}/messages")
        self.assertTrue(history["messages"][0]["isDeleted"])
        self.assertEqual(history["messages"][0]["content"], "")

    def test_direct_messages_are_friend_only_and_persistent(self):
        alex = self.signup("alex", "password123")
        alex_cookie, alex_csrf = self.cookie, self.csrf

        self.cookie = None
        self.csrf = None
        blair = self.signup("blair", "password123")
        blair_cookie, blair_csrf = self.cookie, self.csrf

        self.cookie, self.csrf = alex_cookie, alex_csrf
        self.request("POST", "/api/dms/start", {"userId": blair["user"]["id"]}, expected=403)
        self.request("POST", f"/api/friends/{blair['user']['id']}/request", expected=201)

        self.cookie, self.csrf = blair_cookie, blair_csrf
        friends = self.request("GET", "/api/friends")
        self.request("POST", f"/api/friends/requests/{friends['incoming'][0]['id']}/accept")

        self.cookie, self.csrf = alex_cookie, alex_csrf
        dm_payload = self.request("POST", "/api/dms/start", {"userId": blair["user"]["id"]})
        conversation_id = dm_payload["conversation"]["id"]
        message_payload = self.request(
            "POST",
            f"/api/dms/{conversation_id}/messages",
            {"content": "private hello"},
            expected=201,
        )
        self.assertEqual(message_payload["message"]["content"], "private hello")

        self.cookie, self.csrf = blair_cookie, blair_csrf
        conversations = self.request("GET", "/api/dms")
        self.assertEqual(conversations["conversations"][0]["user"]["username"], "alex")
        history = self.request("GET", f"/api/dms/{conversation_id}/messages")
        self.assertEqual(history["messages"][0]["content"], "private hello")

        self.cookie, self.csrf = alex_cookie, alex_csrf
        deleted = self.request("POST", f"/api/dm-messages/{message_payload['message']['id']}/delete")
        self.assertTrue(deleted["message"]["isDeleted"])

        self.cookie, self.csrf = blair_cookie, blair_csrf
        history = self.request("GET", f"/api/dms/{conversation_id}/messages")
        self.assertTrue(history["messages"][0]["isDeleted"])

    def test_server_avatar_and_owner_leave_transfer(self):
        self.signup("alex", "password123")
        alex_cookie, alex_csrf = self.cookie, self.csrf
        server_payload = self.request("POST", "/api/servers", {"name": "Lab"}, expected=201)
        server = server_payload["server"]
        avatar = "data:image/png;base64,AAAA"
        updated = self.request("POST", f"/api/servers/{server['id']}/avatar", {"avatarData": avatar})
        self.assertEqual(updated["server"]["avatarData"], avatar)

        self.cookie = None
        self.csrf = None
        blair = self.signup("blair", "password123")
        blair_cookie, blair_csrf = self.cookie, self.csrf
        joined = self.request("POST", "/api/servers/join", {"inviteCode": server["inviteCode"]})
        self.assertEqual(joined["server"]["id"], server["id"])
        self.request("POST", f"/api/servers/{server['id']}/avatar", {"avatarData": avatar}, expected=403)

        self.cookie, self.csrf = alex_cookie, alex_csrf
        left = self.request("POST", f"/api/servers/{server['id']}/leave")
        self.assertEqual(left["message"], "Left server.")
        alex_servers = self.request("GET", "/api/servers")
        self.assertEqual(alex_servers["servers"], [])

        self.cookie, self.csrf = blair_cookie, blair_csrf
        blair_servers = self.request("GET", "/api/servers")
        self.assertEqual(blair_servers["servers"][0]["ownerId"], blair["user"]["id"])
        self.assertEqual(blair_servers["servers"][0]["role"], "owner")


if __name__ == "__main__":
    unittest.main()
