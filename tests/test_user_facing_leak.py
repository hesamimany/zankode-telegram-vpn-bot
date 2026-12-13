# -*- coding: utf-8 -*-
"""Buyer-facing output must not leak panel vocabulary or internal client ids."""

import base64
import json
import tempfile
import unittest
from pathlib import Path

import httpx

from zankode import storage, ui
from zankode.xui import XUIClient, XUISettings


class UserFacingLeakTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = storage.DB_PATH
        storage.DB_PATH = Path(self.tmp.name) / "leak.db"
        storage.init_db()
        with storage.db() as c:
            c.execute("DELETE FROM plans")
            n = storage.now()
            c.execute(
                "INSERT INTO users(user_id,username,full_name,is_blocked,created_at,last_seen) "
                "VALUES(?,?,?,?,?,?)",
                (200, "u", "User", 0, n, n),
            )
            self.pid = c.execute(
                "INSERT INTO plans(title,price,description,duration_days,provision_mode,"
                "xui_inbound_ids,xui_traffic_gb,xui_ip_limit,is_active,created_at,updated_at) "
                "VALUES('Plan X',100000,'x',30,'xui','1',50,2,1,?,?)",
                (n, n),
            ).lastrowid
        self.plan = storage.get_plan(self.pid)
        self.oid = storage.create_order(200, self.plan)
        storage.update_status(self.oid, storage.COMPLETED, completed=True)
        storage.upsert_xui_service(
            self.oid, 200, self.pid, "zk_200_1", "uuid-1", "sub-1", [1], 0, 0, 2,
        )

    async def asyncTearDown(self):
        storage.DB_PATH = self.old_db
        self.tmp.cleanup()

    async def test_order_screen_hides_panel_wording_and_client_identifier(self):
        text = ui.user_order_text(storage.get_order(self.oid))
        self.assertNotIn("3X-UI", text)
        self.assertNotIn("zk_200_1", text)
        self.assertIn("وضعیت سرویس", text)

    async def test_link_remark_is_rewritten_to_neutral_label(self):
        vmess_payload = {"v": "2", "ps": "zk_200_1", "add": "example.com", "port": "443", "id": "uuid"}
        vmess_link = "vmess://" + base64.b64encode(
            json.dumps(vmess_payload).encode()
        ).decode()

        def handler(request: httpx.Request):
            if "/panel/api/clients/links/" in request.url.path:
                return httpx.Response(200, json={
                    "success": True,
                    "obj": [vmess_link, "vless://uuid@example.com:443?type=tcp#zk_200_1"],
                })
            return httpx.Response(404, text="unexpected")

        xui = XUIClient(XUISettings(
            base_url="https://panel.example",
            api_token="token",
            api_mode="modern",
            sub_url_template="",
        ), transport=httpx.MockTransport(handler))

        credential = await xui.delivery_credential("sub-1", "zk_200_1")

        self.assertNotIn("zk_200_1", credential)
        vmess_line, vless_line = credential.splitlines()
        decoded = json.loads(base64.b64decode(vmess_line[len("vmess://"):]).decode())
        self.assertEqual(decoded["ps"], "Zankode VPN")
        self.assertEqual(decoded["add"], "example.com")
        self.assertFalse(vless_line.endswith("zk_200_1"))


if __name__ == "__main__":
    unittest.main()