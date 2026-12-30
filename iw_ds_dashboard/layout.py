"""Native Odoo Spreadsheet snapshot, generated per authenticated viewer."""
from .calculations import achievement


def snapshot(data, locale):
    channel_label = (data.get("channel_label") or "").strip()
    team_label = (data.get("team_label") or "").strip()
    if not channel_label or not team_label:
        raise ValueError("Dashboard scope labels are missing")
    cells, styles, rows = {}, {}, {}
    styles_catalog = {
        "1": {"fontSize": 23, "bold": True, "textColor": "#B95619"},
        "2": {"fontSize": 11, "textColor": "#65748B"},
        "3": {"fontSize": 14, "bold": True, "fillColor": "#FBE7D5", "textColor": "#713F21"},
        "4": {"fontSize": 12, "bold": True, "fillColor": "#E6EEF5", "textColor": "#334155"},
        "5": {"fontSize": 22, "bold": True, "textColor": "#172A3A", "fillColor": "#FFFFFF"},
        "6": {"fontSize": 12, "textColor": "#263548", "fillColor": "#FFFFFF"},
        "7": {"fontSize": 12, "textColor": "#166534", "fillColor": "#DCFCE7", "bold": True},
        "8": {"fontSize": 12, "textColor": "#854D0E", "fillColor": "#FEF9C3", "bold": True},
        "9": {"fontSize": 12, "textColor": "#9A3412", "fillColor": "#FFEDD5", "bold": True},
        "10": {"fontSize": 12, "textColor": "#64748B", "fillColor": "#F1F5F9"},
        "11": {"fontSize": 12, "textColor": "#9A3412", "fillColor": "#FFF3E8", "bold": True},
    }

    def put(col, row, value, style=6):
        address = f"{col}{row}"
        # All content is plain text; amounts are formatted server-side. Never
        # evaluate names or user-maintained text as spreadsheet formulas.
        text = str(value)
        cells[address] = "'" + text if text.startswith(("=", "+", "-", "@")) else text
        styles[address] = style

    def band(row, label):
        for col in "ABCDEF":
            put(col, row, label if col == "A" else "", 3)
        rows[str(row - 1)] = {"size": 32}

    def money(value):
        return f"HK${value:,.2f}"

    def percent(value):
        return "—" if value is None else f"{value * 100:.2f}%"

    def target_table(start, label, sales, targets):
        band(start, label)
        for col, label in zip("ABCDEF", ["Level", "Target", "Sales", "Achieve %", "Time Pass %", "進度"]):
            put(col, start + 1, label, 4)
        for i in range(4):
            row = start + 2 + i
            target = targets[i]
            achieved, pace, status = achievement(sales, target, data["time_pass"])
            label = {"unset": "目標未設定", "no_calendar": "未有時間比較", "green": "達到／超前進度", "yellow": "稍為落後（≤15%）", "orange": "落後超過15%"}[status]
            status_style = {"green": 7, "yellow": 8, "orange": 9}.get(status, 10)
            for col, value in zip("ABCDEF", [f"LV{i+1}", money(target) if target else "未設定", money(sales), percent(achieved), percent(data["time_pass"]), label]):
                put(col, row, value, status_style if col == "F" else 6)

    put("A", 1, f"{channel_label} Dashboard", 1)
    rows["0"] = {"size": 40}
    put("A", 2, data["viewer_name"], 4)
    put("B", 2, data["month_label"], 2)
    put("D", 2, "更新（香港時間）", 2)
    put("E", 2, data["updated"], 2)
    put("A", 4, "Customer Owner Sales", 3)
    put("D", 4, "Order Creator Sales", 3)
    put("A", 5, money(data["own"]), 5)
    put("D", 5, money(data["created"]), 5)
    rows["4"] = {"size": 44}
    put("A", 6, "本人客戶歸屬銷售", 2)
    put("D", 6, "包括代同事開單", 2)
    if data["working_total"] is None:
        put("A", 7, "本月工作日曆未設定", 10)
    else:
        put("A", 7, f"工作日：{data['working_elapsed']} / {data['working_total']} 日", 2)
        put("C", 7, f"時間進度：{percent(data['time_pass'])}", 2)
    target_table(9, f"{team_label} 本月目標", data["team_total"], data["team_targets"])
    target_table(17, "我的本月目標 · Customer Owner", data["own"], data["own_targets"])
    band(25, f"{team_label} 團隊排名")
    for col, label in zip("ABC", ["排名", "銷售同事", "Customer Owner Sales"]):
        put(col, 26, label, 4)
    for row, (rank, uid, name, amount) in enumerate(data["ranking"], 27):
        style = 11 if uid == data["viewer_id"] else 6
        for col, value in zip("ABC", [rank, name, money(amount)]):
            put(col, row, value, style)
    end = 27 + len(data["ranking"])
    put("B", end, "團隊合計", 4)
    put("C", end, money(data["team_total"]), 4)
    notes = [
        f"範圍：Sales Channel = {channel_label}；只計已過帳發票及貸項。",
        "日期：本月 Invoice Date 至今日；金額：未稅淨額，以公司幣別 HKD 計。",
        "個人歸屬按來源訂單目前 Customer Owner／原始 Order Creator。",
        f"團隊業績及排名只計 {team_label} 團隊成員的 Customer Owner Sales。",
        "重新載入 Dashboard 會更新結果；目標未設定時不計達標率。",
    ]
    if data["unresolved"]:
        notes.insert(0, f"有未能確定歸屬的 {channel_label} 單據；本頁只列已確認歸屬的金額，請管理員核對。")
    for row, note in enumerate(notes, end + 2):
        put("A", row, note, 2)
    sheet = {
        "id": "iw-direct-sales-results", "name": "Results", "colNumber": 6,
        "rowNumber": max(42, end + len(notes) + 3),
        "cols": {str(i): {"size": n} for i, n in enumerate([235, 130, 145, 110, 115, 165])},
        "rows": rows, "cells": cells, "styles": styles, "formats": {}, "borders": {},
        "merges": [], "figures": [], "areGridLinesVisible": False, "isVisible": True,
        "backgroundColor": "#F8FAFC", "conditionalFormats": [], "dataValidationRules": [],
        "tables": [], "headerGroups": {"ROW": [], "COL": []}, "comments": {},
    }
    return {"version": "19.3.10", "revisionId": "START_REVISION", "sheets": [sheet],
            "customTableStyles": {}, "listNextId": 1, "namedRanges": {}, "odooLinkReferences": {}, "pivotNextId": 1, "uniqueFigureIds": True,
            "styles": styles_catalog, "formats": {}, "borders": {},
            "settings": {"locale": locale}, "pivots": {}, "lists": {}, "globalFilters": []}
