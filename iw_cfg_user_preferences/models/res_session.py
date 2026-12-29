from odoo import api, models
from odoo.exceptions import AccessError


def compute_session_info_compat(sessions, native_compute):
    """Handle only a verified onchange copy of its own persisted session.

    Native sessions use the original implementation, including active-device
    selection and all existing access rules. Never use sudo, change a device,
    or manufacture a session record. This compatibility path is intended for
    the pinned native revision and must be reviewed on upgrade.
    """
    native = sessions.browse()
    for session in sessions:
        owner = session.user_id
        if session.id or not session._origin.id or owner.id or not owner._origin.id:
            native |= session
            continue
        original = session._origin
        original.check_access("read")
        if original.user_id.id != owner._origin.id or original.session_identifier != session.session_identifier:
            raise AccessError("Session identity mismatch.")
        for name in ("device_ids", "ip_address", "user_agent", "country", "city", "first_activity"):
            session[name] = original[name]
    if native:
        native_compute(native)


class ResSession(models.Model):
    _inherit = "res.session"

    @api.model
    def new(self, values=None, origin=None, ref=None):
        # NewId equality is based on the origin, so a warmed onchange copy
        # can already have cached field values before a compute is called.
        # Check access and supplied identity before creating that copy.
        if origin is not None and origin._origin:
            original = self.browse(origin._origin.id)
            original.check_access("read")
            values = values or {}
            if ("session_identifier" in values
                    and values["session_identifier"] != original.session_identifier):
                raise AccessError("Session identity mismatch.")
            if "user_id" in values:
                owner = values["user_id"]
                if isinstance(owner, dict):
                    owner = owner.get("id")
                elif isinstance(owner, tuple):
                    owner = owner[0] if owner else None
                if isinstance(owner, models.BaseModel):
                    if owner._name != "res.users" or len(owner) != 1:
                        raise AccessError("Session identity mismatch.")
                    owner = owner._origin.id
                else:
                    owner = self.env["res.users"].browse(owner)._origin.id
                if owner != original.user_id.id:
                    raise AccessError("Session identity mismatch.")
        return super().new(values=values, origin=origin, ref=ref)

    @api.depends_context("uid")
    def _compute_session_info(self):
        compute_session_info_compat(
            self, lambda records: super(ResSession, records)._compute_session_info()
        )
