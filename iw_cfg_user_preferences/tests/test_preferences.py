from odoo import Command, fields
from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase, new_test_user, tagged


@tagged("post_install", "-at_install")
class TestPreferenceLanguageSwitch(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        langs = cls.env["res.lang"].with_context(active_test=False).search(
            [("code", "in", ["en_GB", "zh_HK"])]
        )
        if len(langs) != 2:
            raise AssertionError("Expected both language definitions")
        langs.write({"active": True})
        common = dict(
            company_id=cls.env.company.id,
            company_ids=[Command.set(cls.env.company.ids)],
            lang="en_GB",
        )
        cls.admin = new_test_user(
            cls.env, login="iw-prefs-r237-admin-test", groups="base.group_system", **common
        )
        cls.ordinary = new_test_user(
            cls.env, login="iw-prefs-r237-user-test", groups="base.group_user", **common
        )
        cls.session_ids = {}
        now = fields.Datetime.now()
        for actor, label in ((cls.admin, "admin"), (cls.ordinary, "user")):
            cls.env["res.device.log"].create({
                "user_id": actor.id,
                "session_identifier": "iw-prefs-r237-test-" + label,
                "ip_address": "192.0.2.1" if label == "admin" else "192.0.2.2",
                "user_agent": "Mozilla/5.0 (X11; Linux x86_64) Chrome/100.0.0.0",
                "first_activity": now,
                "last_activity": now,
            })
            cls.env.flush_all()
            cls.env.invalidate_all()
            session = cls.env["res.session"].with_user(actor).search([
                ("user_id", "=", actor.id),
                ("session_identifier", "=", "iw-prefs-r237-test-" + label),
            ])
            if len(session) != 1:
                raise AssertionError("Expected one synthetic session")
            cls.session_ids[actor.id] = session.id

    def _session(self, actor):
        return self.env["res.session"].with_user(actor).browse(self.session_ids[actor.id])

    def _snapshot(self, session):
        return (
            session.device_ids.ids, session.ip_address, session.user_agent,
            session.country, session.city, session.first_activity,
        )

    def _test_actor(self, actor):
        user = self.env["res.users"].with_user(actor).browse(actor.id)
        self.assertFalse(user.env.su)
        session = self._session(actor)
        expected = self._snapshot(session)
        self.assertTrue(expected[0])
        spec = {"lang": {}, "session_ids": {"fields": {
            name: {} for name in ("id", "device_type", "display_name", "ip_address",
                                  "first_activity", "is_current", "user_agent", "last_activity")
        }}}
        for old, new in (("en_GB", "zh_HK"), ("zh_HK", "en_GB")):
            self.assertEqual(user.lang, old)
            virtual = user.new(
                {"lang": new, "session_ids": [Command.link(session.id)]},
                origin=user,
            ).session_ids
            self.assertEqual(self._snapshot(virtual), expected)
            self.assertEqual(virtual.device_type, session.device_type)
            result = user.onchange({
                "id": actor.id, "lang": new,
                "session_ids": [Command.update(session.id, {"id": session.id})],
            }, ["lang"], spec)
            self.assertIsInstance(result, dict)
            self.assertFalse(result.get("warning"))
            user.write({"lang": new})
            self.env.flush_all()
            self.env.invalidate_all()
            self.assertEqual(user.lang, new)
        self.assertEqual(self._snapshot(session), expected)

    def test_admin_both_directions(self):
        self._test_actor(self.admin)

    def test_ordinary_both_directions(self):
        self._test_actor(self.ordinary)

    def test_original_access_and_virtual_identity(self):
        ordinary = self.env["res.users"].with_user(self.ordinary).browse(self.ordinary.id)
        session = self._session(self.ordinary)
        other = self._session(self.admin).with_user(self.ordinary)
        with self.assertRaises(AccessError):
            other.check_access("read")
        for origin, identifier in (
            (session, "iw-prefs-r237-mismatch"),
            (other, "iw-prefs-r237-test-admin"),
        ):
            self.env.invalidate_all()
            with self.assertRaises(AccessError):
                session.browse().new({
                    "user_id": ordinary.new({}, origin=ordinary),
                    "session_identifier": identifier,
                }, origin=origin)
        # Guard also refuses a different owner with the correct identifier.
        with self.assertRaises(AccessError):
            session.browse().new({
                "user_id": self.admin.id,
                "session_identifier": "iw-prefs-r237-test-user",
            }, origin=session)
        # Ordinary user can still make a legitimate virtual copy of own session.
        valid = session.browse().new({
            "user_id": ordinary.new({}, origin=ordinary),
            "session_identifier": "iw-prefs-r237-test-user",
        }, origin=session)
        self.assertTrue(valid.device_ids)

    def test_warm_cache_cross_user_isolation(self):
        admin = self.env["res.users"].with_user(self.admin).browse(self.admin.id)
        ordinary = self.env["res.users"].with_user(self.ordinary).browse(self.ordinary.id)
        source = self._session(self.admin)
        self.env.invalidate_all()
        normal = admin.new({
            "lang": "zh_HK", "session_ids": [Command.link(source.id)],
        }, origin=admin).session_ids
        self.assertTrue(normal.device_ids)
        self.assertEqual(normal.ip_address, "192.0.2.1")
        other = source.with_user(self.ordinary)
        with self.assertRaises(AccessError):
            other.check_access("read")
        with self.assertRaises(AccessError):
            other.browse().new({
                "user_id": ordinary.new({}, origin=ordinary),
                "session_identifier": "iw-prefs-r237-test-admin",
            }, origin=other)
        with self.assertRaises(AccessError):
            other.browse().new({}, origin=other)
