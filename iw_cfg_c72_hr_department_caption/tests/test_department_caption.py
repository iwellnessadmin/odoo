from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestDepartmentCaption(TransactionCase):
    def test_native_field_contract(self):
        line = self.env["account.analytic.line"]
        field = line._fields["department_id"]
        self.assertEqual(field.string, "HR Department")
        self.assertEqual(field.type, "many2one")
        self.assertEqual(field.comodel_name, "hr.department")
        self.assertEqual(field.compute, "_compute_department_id")
        self.assertTrue(field.store)
        self.assertTrue(field.compute_sudo)
        self.assertTrue(field.readonly)
        self.assertFalse([f.name for f in line._fields.values()
                          if f.string == "HR Department" and f.name != field.name])
        # A configuration-only replay may create the Department analytic plan later.
        for other in line._fields.values():
            if other.name != field.name and other.string == "Department":
                self.assertEqual(other.type, "many2one")
                self.assertEqual(other.comodel_name, "account.analytic.account")
