# -*- coding: utf-8 -*-
"""Customer-named services + canonical 3X-UI panel comment.

Covers the O1+O2+O4 design:
- alias stored locally on the root order (renewals inherit it);
- every panel stamp (create / renew / alias change) renders the same canonical
  comment carrying brand, service key, alias, plan title and Telegram identity;
- the tgId stays the Telegram user id, and the free test client is stamped the
  same way.
"""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import services, storage
from zankode.handlers import messages as msg_handlers
from zankode.handlers import user as user_handlers
from zankode.utils import brand
from zankode.xui import XUIClientStatus, XUIProvisionedClient


class _User:
    def __init__(self, uid, username=None, full_name=None, first_name=None):
        self.id = uid
        self.username = username if username is not None else f"u{uid}"
        if full_name is not None:
            self.full_name = full_name
        elif first_name is not None:
            self.full_name = first_name
        else:
            self.full_name = f"User {uid}"
        self.first_name = self.full_name.split(" ")[0]
        self.last_name = ""


class _Query:
    def __init__(self, uid, data, user=None):
        self.from_user = user or _User(uid)
        self.data = data
        self.message = SimpleNamespace()


class _Message:
    def __init__(self, text=None, photo=None):
        self.text = text
        self.photo = photo
        self.replies = []

    async def reply_text(self, text, **kwargs):
        self.replies.append(text)
        return SimpleNamespace(message_id=len(self.replies))


class _Update:
    def __init__(self, uid, text=None, user=None):
        self.effective_user = user or _User(uid)
        self.effective_message = _Message(text=text)
        self.effective_chat = SimpleNamespace(id=uid, type="private")


class _Bot:
    def __init__(self):
        self.messages = []

    async def send_message(self, chat_id, text, **kwargs):
        self.messages.append((chat_id, text, kwargs))
        return SimpleNamespace(message_id=len(self.messages))

    async def send_document(self, *args, **kwargs):
        return SimpleNamespace(message_id=1)


class _FakeXUI:
    create_comments = []
    renew_comments = []
    update_calls = []
    last = None

    def __init__(self):
        self.configured = True

    def subscription_url(self, sub_id, email=""):
        return f"https://sub.example/sub/{sub_id}"

    async def delivery_credential(self, sub_id, email=""):
        return self.subscription_url(sub_id, email)

    async def create_client(self, **kwargs):
        type(self).create_comments.append(kwargs.get("comment"))
        type(self).last = dict(kwargs)
        return XUIProvisionedClient(
            email=kwargs["email"],
            uuid="uuid-1",
            sub_id="sub-1",
            inbound_ids=list(kwargs["inbound_ids"]),
            total_bytes=int(kwargs["total_bytes"]),
            expiry_ms=int(kwargs["expiry_ms"]),
            limit_ip=int(kwargs["limit_ip"]),
            subscription_url="https://sub.example/sub/sub-1",
            raw={"success": True},
        )

    async def status(self, email):
        data = type(self).last or {}
        return XUIClientStatus(
            email=email,
            enabled=True,
            total_bytes=int(data.get("total_bytes", 0)),
            used_bytes=0,
            expiry_ms=int(data.get("expiry_ms", 0)),
            limit_ip=int(data.get("limit_ip", 0)),
            inbound_ids=list(data.get("inbound_ids", [])),
            sub_id="sub-1",
            online=None,
            raw={},
        )

    async def renew_client(
        self, email, *, target_expiry_ms=None, total_bytes=None, limit_ip=None,
        reset_traffic=True, tg_id=None, comment=None, **kwargs,
    ):
        type(self).renew_comments.append(comment)
        data = dict(type(self).last or {})
        data["email"] = email
        if target_expiry_ms is not None:
            data["expiry_ms"] = int(target_expiry_ms)
        if total_bytes is not None:
            data["total_bytes"] = int(total_bytes)
        if limit_ip is not None:
            data["limit_ip"] = int(limit_ip)
        type(self).last = data
        return await self.status(email)

    async def update_client(self, email, **changes):
        type(self).update_calls.append((email, dict(changes)))
        return {"success": True}

    async def reset_traffic(self, email):
        return {"success": True}


class ServiceAliasTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = storage.DB_PATH
        self.old_svc_db = services.DB_PATH
        self.old_admin = storage.ADMIN_USER_ID
        db_path = Path(self.tmp.name) / "alias.db"
        storage.DB_PATH = db_path
        services.DB_PATH = db_path
        storage.init_db()
        storage.ADMIN_USER_ID = 9001
        storage.invalidate_role_cache()
        with storage.db() as c:
            c.execute("DELETE FROM plans")
            n = storage.now()
            c.executemany(
                "INSERT INTO users(user_id,username,full_name,is_blocked,created_at,last_seen) VALUES(?,?,?,?,?,?)",
                [
                    (100, "tester", "Tester One", 0, n, n),
                    (101, "other", "Other Person", 0, n, n),
                ],
            )
            c.execute(
                "INSERT INTO plans(title,price,description,duration_days,provision_mode,"
                "xui_inbound_ids,xui_traffic_gb,xui_ip_limit,is_active,created_at,updated_at) "
                "VALUES('XUI 50GB',100000,'xui',30,'xui','1,2',50,2,1,?,?)",
                (n, n),
            )
            c.execute(
                "INSERT INTO plans(title,price,description,duration_days,provision_mode,"
                "xui_inbound_ids,xui_traffic_gb,xui_ip_limit,is_active,created_at,updated_at) "
                "VALUES('Local 10GB',50000,'inv',30,'inventory','',10,1,1,?,?)",
                (n, n),
            )
        self.xui_plan = [p for p in storage.active_plans() if p["provision_mode"] == "xui"][0]
        self.inv_plan = [p for p in storage.active_plans() if p["provision_mode"] == "inventory"][0]
        self.old_client_cls = services.XUIClient
        services.XUIClient = _FakeXUI
        _FakeXUI.create_comments = []
        _FakeXUI.renew_comments = []
        _FakeXUI.update_calls = []
        _FakeXUI.last = None

    async def asyncTearDown(self):
        services.XUIClient = self.old_client_cls
        storage.DB_PATH = self.old_db
        services.DB_PATH = self.old_svc_db
        storage.ADMIN_USER_ID = self.old_admin
        storage.invalidate_role_cache()
        self.tmp.cleanup()

    # ---------------- helpers ----------------

    async def _xui_service(self, uid=100, *, alias=None):
        oid = storage.create_order(uid, self.xui_plan, storage.iran_now(), "test")
        storage.update_status(oid, storage.APPROVED, approved=True)
        ok = await services.fulfill_approved_order(
            SimpleNamespace(bot=_Bot()), oid, actor="test"
        )
        self.assertTrue(ok)
        if alias is not None:
            storage.set_service_alias(oid, alias)
        return oid

    def _completed_inventory(self, uid=100):
        oid = storage.create_order(uid, self.inv_plan, storage.iran_now(), "test")
        storage.update_status(oid, storage.APPROVED, approved=True)
        storage.finalize_service_delivery(oid, "vless://local-config", owner_uid=uid)
        return oid

    def _context(self):
        return SimpleNamespace(bot=AsyncMock(), application=SimpleNamespace(bot_data={}))

    def _user(self, uid):
        # Real profile values from setUp: message handlers upsert the sender,
        # so a stale fake name would overwrite the identity under test.
        known = {
            100: ("tester", "Tester One"),
            101: ("other", "Other Person"),
        }
        uname, name = known.get(uid, (f"u{uid}", f"User {uid}"))
        return _User(uid, username=uname, full_name=name)

    async def _callback(self, data, uid=100):
        q = _Query(uid, data, user=self._user(uid))
        answer = AsyncMock()
        edit = AsyncMock()
        with patch.object(user_handlers, "answer", answer), \
                patch.object(user_handlers, "edit", edit):
            await user_handlers.user_callback(q, self._context(), data)
        return answer, edit

    async def _send_text(self, text, uid=100):
        update = _Update(uid, text=text, user=self._user(uid))
        with patch.object(msg_handlers, "rate_limit", lambda *a, **k: False), \
                patch.object(msg_handlers, "access_ok", AsyncMock(return_value=True)):
            await msg_handlers.messages(update, self._context())
        return update.effective_message

    # ---------------- O1: local alias ----------------

    async def test_alias_lives_on_root_order_and_renewals_share_it(self):
        oid = await self._xui_service()
        renewal = storage.create_order(100, self.xui_plan, storage.iran_now(), "test",
                                       renew_parent_order_id=oid)
        root_id, saved = storage.set_service_alias(renewal, "خانه")
        self.assertEqual(root_id, oid)
        self.assertEqual(saved, "خانه")
        self.assertEqual(storage.service_alias(oid), "خانه")
        self.assertEqual(storage.service_alias(renewal), "خانه")
        rows = [r for r in storage.delivered_services(100) if int(r["id"]) == oid]
        self.assertEqual(rows[0]["service_alias"], "خانه")

    def test_alias_cleanup_is_one_line_and_clearable(self):
        oid = self._completed_inventory()
        storage.set_service_alias(oid, "  VPN\tخانه   من \n دوم ")
        self.assertEqual(storage.service_alias(oid), "VPN خانه من دوم")
        storage.set_service_alias(oid, "")
        self.assertEqual(storage.service_alias(oid), "")

    async def test_user_renames_service_from_order_screen(self):
        oid = self._completed_inventory()

        _, edit = await self._callback(f"u:order:{oid}")
        cbs = [b.callback_data for row in edit.await_args.args[2].inline_keyboard for b in row]
        self.assertIn(f"u:svcname:{oid}", cbs)

        _, edit = await self._callback(f"u:svcname:{oid}")
        action = storage.get_action(100)
        self.assertEqual(action["action"], "service_alias")
        self.assertEqual(action["payload"], str(oid))

        message = await self._send_text("خانه")
        self.assertTrue(any("خانه" in r for r in message.replies))
        self.assertIsNone(storage.get_action(100), "staged prompt must clear after saving")
        self.assertEqual(storage.service_alias(oid), "خانه")

        _, edit = await self._callback("u:services")
        labels = [b.text for row in edit.await_args.args[2].inline_keyboard for b in row]
        self.assertTrue(any("خانه" in label for label in labels), labels)

        _, edit = await self._callback(f"u:order:{oid}")
        cbs = [b.callback_data for row in edit.await_args.args[2].inline_keyboard for b in row]
        self.assertIn(f"u:svcnameclr:{oid}", cbs)

        await self._callback(f"u:svcnameclr:{oid}")
        self.assertEqual(storage.service_alias(oid), "")
        self.assertIsNone(storage.get_action(100))

    async def test_alias_input_is_validated_and_owned(self):
        oid = self._completed_inventory()

        await self._callback(f"u:svcname:{oid}")
        message = await self._send_text("x" * (storage.ALIAS_MAX_LEN + 5))
        self.assertTrue(any(str(storage.ALIAS_MAX_LEN) in r for r in message.replies))
        self.assertEqual(storage.service_alias(oid), "")
        self.assertIsNotNone(storage.get_action(100), "a bad value keeps the prompt armed")

        # Another user can never rename this service, even with a forged payload.
        storage.set_action(101, "service_alias", str(oid))
        message = await self._send_text("دزدیده", uid=101)
        self.assertEqual(storage.service_alias(oid), "")
        self.assertIsNone(storage.get_action(101))
        self.assertTrue(any("قابل نام‌گذاری نیست" in r for r in message.replies))

    async def test_pressing_another_button_disarms_the_rename_prompt(self):
        oid = self._completed_inventory()
        await self._callback(f"u:svcname:{oid}")
        self.assertIsNotNone(storage.get_action(100))
        await self._callback("u:home")
        self.assertIsNone(storage.get_action(100))

    # ---------------- O2/O4: canonical panel comment ----------------

    def test_comment_carries_every_important_value(self):
        oid = self._completed_inventory()
        storage.set_service_alias(oid, "خانه")
        comment = services.xui_client_comment(oid, 100)
        self.assertIn(brand(), comment)
        self.assertIn(f"svc #{oid}", comment)
        self.assertIn("خانه", comment)
        self.assertIn("Local 10GB", comment)
        self.assertIn("tg 100", comment)
        self.assertIn("@tester", comment)
        self.assertIn("Tester One", comment)
        self.assertLessEqual(len(comment), services.XUI_COMMENT_MAX)

    def test_comment_stays_under_the_cap_and_keeps_identity(self):
        with storage.db() as c:
            c.execute("UPDATE users SET full_name=? WHERE user_id=100", ("N" * 180,))
        oid = self._completed_inventory()
        storage.set_service_alias(oid, "A" * storage.ALIAS_MAX_LEN)
        comment = services.xui_client_comment(oid, 100)
        self.assertLessEqual(len(comment), services.XUI_COMMENT_MAX)
        self.assertIn("tg 100", comment)
        self.assertIn("@tester", comment)
        self.assertIn(f"svc #{oid}", comment)

    async def test_create_and_renew_stamp_the_same_comment(self):
        root = await self._xui_service()
        created = _FakeXUI.create_comments[-1]
        self.assertIsNotNone(created)

        renewal = storage.create_order(100, self.xui_plan, storage.iran_now(), "test",
                                       renew_parent_order_id=root)
        storage.update_status(renewal, storage.APPROVED, approved=True)
        self.assertTrue(await services.fulfill_approved_order(
            SimpleNamespace(bot=_Bot()), renewal, actor="test"
        ))
        renewed = _FakeXUI.renew_comments[-1]
        self.assertEqual(renewed, created, "renewal must stamp the same comment as create")

        # Alias change re-stamps the panel; the next renewal keeps that string.
        storage.set_service_alias(root, "دفتر")
        self.assertTrue(await services.restamp_xui_comment(root))
        email, changes = _FakeXUI.update_calls[-1]
        self.assertEqual(email, f"zk_100_{root}")
        self.assertEqual(changes["tgId"], 100)
        self.assertIn("دفتر", changes["comment"])
        self.assertEqual(changes["comment"], services.xui_client_comment(root, 100))

        renewal2 = storage.create_order(100, self.xui_plan, storage.iran_now(), "test",
                                        renew_parent_order_id=root)
        storage.update_status(renewal2, storage.APPROVED, approved=True)
        self.assertTrue(await services.fulfill_approved_order(
            SimpleNamespace(bot=_Bot()), renewal2, actor="test"
        ))
        self.assertEqual(_FakeXUI.renew_comments[-1], changes["comment"])

    async def test_rename_from_bot_restamps_the_panel(self):
        root = await self._xui_service()
        storage.set_action(100, "service_alias", str(root))
        message = await self._send_text("سفر")
        self.assertTrue(any("سفر" in r for r in message.replies))
        email, changes = _FakeXUI.update_calls[-1]
        self.assertEqual(email, f"zk_100_{root}")
        self.assertEqual(changes["tgId"], 100)
        self.assertIn("سفر", changes["comment"])
        self.assertIn("tg 100", changes["comment"])
        self.assertIn("@tester", changes["comment"])

    def test_test_client_comment_carries_identity(self):
        comment = services.xui_test_client_comment(100)
        self.assertIn("test account", comment)
        self.assertIn("tg 100", comment)
        self.assertIn("@tester", comment)
        self.assertIn("Tester One", comment)


if __name__ == "__main__":
    unittest.main()
