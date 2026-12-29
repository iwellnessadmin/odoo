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

    @api.depends_context("uid")
    def _compute_session_info(self):
        compute_session_info_compat(
            self, lambda records: super(ResSession, records)._compute_session_info()
        )
