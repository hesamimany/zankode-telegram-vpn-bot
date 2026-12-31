# -*- coding: utf-8 -*-
"""update_client must round-trip a GET payload whose ``id`` came back numeric."""

from __future__ import annotations

import json
import unittest

import httpx

from zankode.xui import XUIClient, XUISettings


class UpdateClientPayloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_numeric_panel_id_is_sent_as_string(self):
        seen = {}

        def handler(request: httpx.Request):
            path = request.url.path
            if "/panel/api/clients/get/" in path:
                return httpx.Response(200, json={"success": True, "obj": {
                    "client": {
                        "id": 42, "email": "zk_1_1", "uuid": "u-1", "subId": "sub",
                        "totalGB": 1000, "expiryTime": 1800000000000, "limitIp": 1,
                        "enable": True, "comment": "keep",
                    },
                    "inboundIds": [1],
                }})
            if "/panel/api/clients/update/" in path:
                seen["body"] = json.loads(request.content.decode())
                return httpx.Response(200, json={"success": True, "obj": None})
            return httpx.Response(404, text="unexpected")

        xui = XUIClient(
            XUISettings(base_url="https://panel.example", api_token="t", api_mode="modern"),
            transport=httpx.MockTransport(handler),
        )
        await xui.update_client("zk_1_1", uuid="new-uuid")
        body = seen["body"]
        self.assertEqual(body["id"], "42")
        self.assertEqual(body["uuid"], "new-uuid")
        self.assertEqual(body["comment"], "keep")

    async def test_string_id_is_left_alone(self):
        seen = {}

        def handler(request: httpx.Request):
            path = request.url.path
            if "/panel/api/clients/get/" in path:
                return httpx.Response(200, json={"success": True, "obj": {
                    "client": {"id": "abc", "email": "zk_1_1", "uuid": "u-1",
                               "subId": "sub", "totalGB": 0, "expiryTime": 0,
                               "limitIp": 0, "enable": True},
                    "inboundIds": [1],
                }})
            if "/panel/api/clients/update/" in path:
                seen["body"] = json.loads(request.content.decode())
                return httpx.Response(200, json={"success": True, "obj": None})
            return httpx.Response(404, text="unexpected")

        xui = XUIClient(
            XUISettings(base_url="https://panel.example", api_token="t", api_mode="modern"),
            transport=httpx.MockTransport(handler),
        )
        await xui.update_client("zk_1_1", comment="x")
        self.assertEqual(seen["body"]["id"], "abc")

    async def test_string_list_fields_become_arrays(self):
        seen = {}

        def handler(request: httpx.Request):
            path = request.url.path
            if "/panel/api/clients/get/" in path:
                return httpx.Response(200, json={"success": True, "obj": {
                    "client": {"id": 7, "email": "zk_1_1", "uuid": "u-1", "subId": "s",
                               "allowedIPs": "", "forwardedPorts": "8080;8443",
                               "totalGB": 0, "expiryTime": 0, "limitIp": 0, "enable": True},
                    "inboundIds": [1],
                }})
            if "/panel/api/clients/update/" in path:
                seen["body"] = json.loads(request.content.decode())
                return httpx.Response(200, json={"success": True, "obj": None})
            return httpx.Response(404, text="unexpected")

        xui = XUIClient(
            XUISettings(base_url="https://panel.example", api_token="t", api_mode="modern"),
            transport=httpx.MockTransport(handler),
        )
        await xui.update_client("zk_1_1", comment="c")
        self.assertEqual(seen["body"]["allowedIPs"], [])
        # forwardedPorts is a Go string field on this API — never turn it into a list
        self.assertEqual(seen["body"]["forwardedPorts"], "8080;8443")


if __name__ == "__main__":
    unittest.main()
