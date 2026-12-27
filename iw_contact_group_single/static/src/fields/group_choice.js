/** @odoo-module **/
export const ROLE_NAMES = Object.freeze(["Customer", "Supplier", "Staff"]);
export function validateChoices(rows) {
    if (!Array.isArray(rows) || rows.length !== ROLE_NAMES.length) {
        throw new Error("Exactly three configured contact groups are required");
    }
    const byName = new Map();
    const ids = new Set();
    for (const row of rows) {
        if (!ROLE_NAMES.includes(row.x_name) || !Number.isSafeInteger(row.id) || row.id <= 0 ||
            byName.has(row.x_name) || ids.has(row.id)) {
            throw new Error("Invalid contact group mapping");
        }
        byName.set(row.x_name, row);
        ids.add(row.id);
    }
    return ROLE_NAMES.map((name) => byName.get(name));
}
export function singleChoiceIds(raw, choices, currentIds) {
    if (!Array.isArray(currentIds) || currentIds.length > 1 ||
        currentIds.some((id) => !choices.some((row) => row.id === id))) {
        throw new Error("Existing contact roles need manual reconciliation");
    }
    if (raw === "") return [];
    if (!/^[1-9][0-9]*$/.test(raw)) throw new Error("Invalid role");
    const id = Number(raw);
    if (!choices.some((row) => row.id === id)) throw new Error("Unapproved role");
    return [id];
}
