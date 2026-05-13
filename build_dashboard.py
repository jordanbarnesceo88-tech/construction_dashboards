# -*- coding: utf-8 -*-
"""Provision Superset: connect Google Sheet, register dataset, build dashboards.

Builds two dashboards:
  1. "Портфель проектов" — portfolio overview with KPIs, cross-filters, native filters
  2. "Карточка проекта" — single-project deep-dive (filter to one project)

Idempotent: re-runs reuse objects by name.
"""
import argparse
import json
import os
import re
import sys
import time
import unicodedata
import uuid
from typing import Any

import requests

BASE = os.getenv("SUPERSET_BASE_URL", "http://localhost:8088").rstrip("/")
USER = os.getenv("ADMIN_USERNAME", "admin")
PASS = os.getenv("ADMIN_PASSWORD", "analyst")

DEFAULT_SHEET_URL = (
    "https://docs.google.com/spreadsheets/d/"
    "1dOkJQzqstwj2ExgYjO7GHXR80tqzCmxIiB_5pdAW1PM/edit#gid=0"
)
DB_NAME = "Google Sheets — Проекты"

# Per-group names — set by apply_group() before main work runs.
SHEET_URL: str = DEFAULT_SHEET_URL
GROUP_LABEL: str = ""
DATASET_NAME: str = "projects_weekly"
DASH_PORTFOLIO: str = "Портфель проектов — еженедельный отчёт"
DASH_PROJECT: str = "Карточка проекта — детальный разрез"

# Per-dashboard branding — set via CLI / apply_branding().
BRAND_NAME: str = "Dashboards"
BRAND_LOGO_URL: str = ""       # empty = no logo, render text-only brand mark
BRAND_COLOR: str = "#1f2937"   # accent color (text + border)
BRAND_BG: str = "#0F766E"      # color of text-mark badge when no logo
DASH_SLUG_SUFFIX: str = "default"  # used to build stable dashboard slugs
CURRENCY: str = "₽"            # currency symbol shown in labels


def _slug(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9]+", "_", s.lower())
    return s.strip("_") or "g"


def apply_branding(brand_name: str, brand_logo_url: str,
                   brand_color: str, brand_bg: str,
                   dash_slug_suffix: str | None = None,
                   currency: str = "₽") -> None:
    global BRAND_NAME, BRAND_LOGO_URL, BRAND_COLOR, BRAND_BG, DASH_SLUG_SUFFIX, CURRENCY
    BRAND_NAME = brand_name or "Dashboards"
    BRAND_LOGO_URL = brand_logo_url or ""
    BRAND_COLOR = brand_color or "#1f2937"
    BRAND_BG = brand_bg or "#0F766E"
    CURRENCY = currency or "₽"
    # Derive slug suffix from explicit arg, else group, else brand name's first word
    if dash_slug_suffix:
        DASH_SLUG_SUFFIX = _slug(dash_slug_suffix)
    elif GROUP_LABEL:
        DASH_SLUG_SUFFIX = _slug(GROUP_LABEL)
    elif BRAND_NAME and BRAND_NAME != "Dashboards":
        DASH_SLUG_SUFFIX = _slug(BRAND_NAME.split()[0])
    else:
        DASH_SLUG_SUFFIX = "default"


def brand_header_md(subtitle: str) -> str:
    """HTML snippet used in a markdown component at the top of each dashboard.
    Renders the logo (if any) + brand name with an accent border."""
    if BRAND_LOGO_URL:
        mark = (
            f'<img src="{BRAND_LOGO_URL}" '
            f'style="height:54px;width:auto;display:block" alt="{BRAND_NAME}">'
        )
    else:
        # Letter-mark badge in brand-bg color
        initials = "".join(w[0] for w in BRAND_NAME.split()[:2]).upper() or "•"
        mark = (
            f'<div style="background:{BRAND_BG};color:#fff;'
            f'padding:10px 18px;border-radius:8px;font-weight:700;'
            f'font-size:20px;letter-spacing:1.5px;'
            f'font-family:system-ui,-apple-system,sans-serif">'
            f'{initials}</div>'
        )
    return (
        f'<div style="display:flex;align-items:center;gap:18px;'
        f'padding:6px 4px 14px 4px;border-bottom:3px solid {BRAND_COLOR}">'
        f'  {mark}'
        f'  <div>'
        f'    <div style="font-size:22px;font-weight:700;color:{BRAND_COLOR};'
        f'letter-spacing:.3px">{BRAND_NAME}</div>'
        f'    <div style="color:#6b7280;font-size:13px;margin-top:2px">{subtitle}</div>'
        f'  </div>'
        f'</div>'
    )


def brand_css() -> str:
    """Per-dashboard CSS. Brand accents + table cell wrapping so long
    free-text cells don't dominate the layout."""
    return (
        f".dashboard .header-with-actions .editable-title input {{ color: {BRAND_COLOR} !important; }}\n"
        f".dashboard .ant-tabs-tab.ant-tabs-tab-active .ant-tabs-tab-btn {{ color: {BRAND_COLOR} !important; font-weight: 600; }}\n"
        f".dashboard .ant-tabs-ink-bar {{ background: {BRAND_COLOR} !important; }}\n"
        f".dashboard h3 {{ color: {BRAND_COLOR}; margin-top: 6px; }}\n"
        ".dashboard table.table-condensed,\n"
        ".dashboard table.table { font-size: 12px; }\n"
        ".dashboard table.table-condensed td,\n"
        ".dashboard table.table td {\n"
        "  max-width: 320px;\n"
        "  white-space: normal !important;\n"
        "  word-break: break-word;\n"
        "  vertical-align: top;\n"
        "  line-height: 1.35;\n"
        "  padding: 6px 8px !important;\n"
        "}\n"
        ".dashboard table.table-condensed th,\n"
        ".dashboard table.table th {\n"
        "  font-size: 12px;\n"
        "  white-space: normal;\n"
        "  padding: 6px 8px !important;\n"
        "}\n"
        ".dashboard .echarts-for-react text { font-size: 11px !important; }\n"
    )


def apply_group(group_label: str, sheet_url: str, schema: str = "ru") -> None:
    global SHEET_URL, GROUP_LABEL, DATASET_NAME, DASH_PORTFOLIO, DASH_PROJECT
    global CLEAN_SQL, SCHEMA
    SHEET_URL = sheet_url
    GROUP_LABEL = (group_label or "").strip()
    SCHEMA = schema
    if GROUP_LABEL:
        DATASET_NAME = f"projects_weekly_{_slug(GROUP_LABEL)}"
        DASH_PORTFOLIO = f"Портфель проектов — {GROUP_LABEL}"
        DASH_PROJECT = f"Карточка проекта — {GROUP_LABEL}"
    else:
        DATASET_NAME = "projects_weekly"
        DASH_PORTFOLIO = "Портфель проектов — еженедельный отчёт"
        DASH_PROJECT = "Карточка проекта — детальный разрез"
    CLEAN_SQL = _build_clean_sql(SHEET_URL, schema)


# ---------- HTTP helpers ----------

session = requests.Session()


def login() -> None:
    """Use form-based session login (Superset's list APIs filter out results
    when called with JWT-only auth in some 4.x builds)."""
    import re

    # JWT for endpoints that prefer it
    r = session.post(
        f"{BASE}/api/v1/security/login",
        json={"username": USER, "password": PASS, "provider": "db", "refresh": True},
        timeout=30,
    )
    r.raise_for_status()
    session.headers["Authorization"] = f"Bearer {r.json()['access_token']}"

    # Session cookie via the HTML login form
    r = session.get(f"{BASE}/login/", timeout=30)
    r.raise_for_status()
    m = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', r.text)
    if m:
        form_csrf = m.group(1)
        r = session.post(
            f"{BASE}/login/",
            data={"username": USER, "password": PASS, "csrf_token": form_csrf},
            allow_redirects=False,
            timeout=30,
        )
        # 302 to root = success
    r = session.get(f"{BASE}/api/v1/security/csrf_token/", timeout=30)
    r.raise_for_status()
    session.headers["X-CSRFToken"] = r.json()["result"]
    session.headers["Referer"] = BASE


def api(method: str, path: str, **kwargs) -> dict[str, Any]:
    backoff = 0.5
    for attempt in range(6):
        r = session.request(method, f"{BASE}{path}", timeout=60, **kwargs)
        if r.status_code == 429:
            time.sleep(backoff)
            backoff *= 2
            continue
        if r.status_code >= 400:
            print(f"[ERR] {method} {path} → {r.status_code}\n{r.text[:1500]}", file=sys.stderr)
            r.raise_for_status()
        return r.json() if r.text else {}
    raise RuntimeError(f"giving up after 429s on {method} {path}")


# ---------- Database & dataset ----------

def _build_clean_sql_ru(sheet_url: str) -> str:
    """SQL for the original sheet (Russian column headers only)."""
    return f"""
SELECT
  "Уникальный ID проекта"                                                 AS project_id_raw,
  "Наименование объекта"                                                   AS project,
  CASE
    WHEN LENGTH("Наименование объекта") > 32
      THEN COALESCE(CAST("Уникальный ID проекта" AS VARCHAR), '·') || ' · ' ||
           SUBSTR("Наименование объекта", 1, 28) || '…'
    ELSE COALESCE(CAST("Уникальный ID проекта" AS VARCHAR), '·') || ' · ' || "Наименование объекта"
  END                                                                       AS project_short,
  "№ договора, дата"                                                       AS contract,
  "Куратор Заказчика"                                                      AS curator_client,
  "Куратор Подрядчика"                                                     AS curator_contractor,
  "Ответственный на участке"                                               AS site_lead,
  "Не начато / В работе / Приостановлено / Завершено"                     AS status,
  "Стадия проекта (ПД / РД / СМР / ПНР / Ввод)"                           AS stage,
  "RAG: Зелёный / Жёлтый / Красный"                                        AS rag,
  "Плановая дата начала"                                                   AS plan_start,
  "Плановая дата окончания"                                                AS plan_end,
  "Фактическая дата начала"                                                AS fact_start,
  "Факт./прогнозная дата окончания"                                        AS fact_end,
  "Отклонение по срокам (дни), формула"                                    AS schedule_dev_days,
  "Причины задержек"                                                       AS delay_reasons,
  "Прогресс СМР план (%)"                                                  AS progress_plan_pct,
  "Прогресс СМР факт (%)"                                                  AS progress_fact_pct,
  "Отклонение прогресса (%), формула"                                      AS progress_dev_pct,
  "Утверждённый бюджет контракта (тыс.руб. без НДС)"                       AS budget_total,
  "Утверждённый бюджет на дату (тыс.руб. без НДС)"                         AS budget_to_date,
  "Остаток незачтенного аванса (тыс.руб. без НДС)"                         AS advance_remaining,
  "Факт. выручка итого (тыс.руб. без НДС)"                                 AS revenue_fact,
  "Остаток по освоению (тыс.руб. без НДС)"                                 AS remaining_to_complete,
  "Освоение бюджета (%), формула"                                          AS budget_used_pct,
  "Факт. дебиторская залолженность (тыс. руб.)"                            AS ar,
  "Кредиторка просрочка (тыс.руб.) — Бухг."                                AS ap_overdue,
  "Объём работ план за месяц — Прораб"                                     AS work_plan_month,
  "Объём работ факт за месяц (млн. руб)— Прораб"                           AS work_fact_month,
  "Производительность (%), формула"                                        AS productivity_pct,
  "Простои (часы) за неделю — Прораб"                                      AS downtime_hours,
  "Причины простоя — Прораб"                                               AS downtime_reasons,
  "Инциденты ТБ за неделю — ОТиПБ"                                         AS safety_incidents,
  "Информация по ТБ (текст)"                                               AS safety_text,
  "Кол-во активных рисков"                                                 AS active_risks,
  "Финансовый эффект рисков (тыс.руб.)"                                    AS risk_financial_impact,
  "Описание ключевых рисков"                                               AS risk_description,
  "Субподрядчик (название, вид работ)"                                     AS subcontractor,
  "Статус субподряда"                                                      AS subcontractor_status,
  "Кол-во активных подрядчиков"                                            AS active_contractors,
  "Техника на объекте"                                                     AS equipment,
  "Состояние техники"                                                      AS equipment_status,
  "Затраты на ГСМ (бухгалтерия) "                                          AS fuel_costs,
  "Трудовые ресурсы факт"                                                  AS labor_fact,
  "Требуемые трудовые ресурсы"                                             AS labor_required,
  "Юридическая тема"                                                       AS legal_topic,
  "Текущий статус"                                                         AS legal_status,
  "Юридический срок/комментарий"                                           AS legal_comment,
  "Примечание общее"                                                       AS notes,
  "Ожид. поступления за будущий месяц (тыс.руб.) — Фин."                   AS expected_receipts,
  "Гарантийное удержание (тыс.руб. без НДС)"                               AS guarantee_retention,
  "Тип инцидента — ОТиПБ"                                                  AS incident_type,
  "Нарушения, замечания, сроки"                                            AS safety_violations,
  "Принятые меры, ответственные"                                           AS safety_measures,
  "Погодные простои (дни) — Прораб"                                        AS weather_downtime,
  "Внешние факторы (текст) — Прораб"                                       AS external_factors,
  "Потенциальные штрафы/претензии"                                         AS potential_penalties,
  "Важные поставки, сроки"                                                 AS supply_info,
  "Срыв сроков поставок"                                                   AS supply_issues,
  "Статус разрешений"                                                      AS permit_status,
  "Экспертизы (пройдена/в работе/замечания)"                               AS expertise_status,
  "Критические регуляторные риски"                                         AS regulatory_risks,
  "Решения, требующие участия акционера"                                   AS shareholder_decision,
  "Статус мер реагирования"                                                AS risk_response_status
FROM "{sheet_url}"
""".strip()


def _build_clean_sql_en(sheet_url: str) -> str:
    """SQL for sheets where row 1 is English machine names and row 2 is
    Russian labels. shillelagh ?headers=1 forces only the first row to be
    treated as the header, exposing the English IDs as column names."""
    # Normalize URL: insert ?headers=1 before the fragment if not already.
    if "headers=" not in sheet_url:
        if "?" in sheet_url and "#" in sheet_url:
            base, frag = sheet_url.split("#", 1)
            sheet_url = f"{base}&headers=1#{frag}"
        elif "#" in sheet_url:
            base, frag = sheet_url.split("#", 1)
            sheet_url = f"{base}?headers=1#{frag}"
        elif "?" in sheet_url:
            sheet_url = f"{sheet_url}&headers=1"
        else:
            sheet_url = f"{sheet_url}?headers=1"
    return f"""
SELECT
  "project_id"                AS project_id_raw,
  "project_name"              AS project,
  CASE
    WHEN LENGTH("project_name") > 32
      THEN COALESCE(CAST("project_id" AS VARCHAR), '·') || ' · ' ||
           SUBSTR("project_name", 1, 28) || '…'
    ELSE COALESCE(CAST("project_id" AS VARCHAR), '·') || ' · ' || "project_name"
  END                         AS project_short,
  "contract_number"           AS contract,
  "curator_customer"          AS curator_client,
  "curator_contractor"        AS curator_contractor,
  "responsible_site"          AS site_lead,
  "project_status"            AS status,
  "project_stage"             AS stage,
  "rag_status"                AS rag,
  "plan_start"                AS plan_start,
  "plan_end"                  AS plan_end,
  "fact_start"                AS fact_start,
  "fact_end"                  AS fact_end,
  "delay_days"                AS schedule_dev_days,
  "delay_reason"              AS delay_reasons,
  "progress_plan_pct"         AS progress_plan_pct,
  "progress_fact_pct"         AS progress_fact_pct,
  "progress_deviation_pct"    AS progress_dev_pct,
  "budget_contract"           AS budget_total,
  "budget_approved"           AS budget_to_date,
  "advance_amount"            AS advance_remaining,
  "fact_costs_total"          AS revenue_fact,
  "budget_remaining"          AS remaining_to_complete,
  "budget_absorption_pct"     AS budget_used_pct,
  "fact_receivables"          AS ar,
  "overdue_payables"          AS ap_overdue,
  "work_volume_plan_week"     AS work_plan_month,
  "work_volume_fact_week"     AS work_fact_month,
  "productivity_pct"          AS productivity_pct,
  "downtime_hours_week"       AS downtime_hours,
  "downtime_reason"           AS downtime_reasons,
  "safety_incidents_week"     AS safety_incidents,
  "safety_info"               AS safety_text,
  "active_risks_count"        AS active_risks,
  "risk_financial_impact"     AS risk_financial_impact,
  "risk_description"          AS risk_description,
  "subcontractor_name"        AS subcontractor,
  "subcontractor_status"      AS subcontractor_status,
  "active_contractors_count"  AS active_contractors,
  "equipment_list"            AS equipment,
  "equipment_status"          AS equipment_status,
  "fuel_costs"                AS fuel_costs,
  "labor_fact"                AS labor_fact,
  "labor_required"            AS labor_required,
  "legal_topic"               AS legal_topic,
  "legal_status"              AS legal_status,
  "legal_deadline"            AS legal_comment,
  "notes"                     AS notes,
  "expected_receipts_month"   AS expected_receipts,
  "guarantee_retention"       AS guarantee_retention,
  "incident_type"             AS incident_type,
  "safety_violations"         AS safety_violations,
  "safety_measures"           AS safety_measures,
  "weather_downtime_days"     AS weather_downtime,
  "external_factors"          AS external_factors,
  "potential_penalties"       AS potential_penalties,
  "supply_info"               AS supply_info,
  "supply_issues"             AS supply_issues,
  "permit_status"             AS permit_status,
  "expertise_status"          AS expertise_status,
  "regulatory_risks"          AS regulatory_risks,
  "shareholder_decision"      AS shareholder_decision,
  "risk_response_status"      AS risk_response_status
FROM "{sheet_url}"
""".strip()


def _build_clean_sql(sheet_url: str, schema: str = "ru") -> str:
    if schema == "en":
        return _build_clean_sql_en(sheet_url)
    return _build_clean_sql_ru(sheet_url)


CLEAN_SQL: str = _build_clean_sql(DEFAULT_SHEET_URL)
SCHEMA: str = "ru"


def ensure_database() -> int:
    existing = api("GET", "/api/v1/database/?q=(page_size:100)")
    for row in existing.get("result", []):
        if row.get("database_name") == DB_NAME:
            return row["id"]
    body = {
        "database_name": DB_NAME,
        "engine": "gsheets",
        "sqlalchemy_uri": "gsheets://",
        "expose_in_sqllab": True,
        "allow_ctas": False,
        "allow_cvas": False,
        "allow_dml": False,
        "allow_run_async": False,
        "extra": json.dumps({"engine_params": {}, "metadata_params": {}}),
    }
    return api("POST", "/api/v1/database/", json=body)["id"]


def ensure_dataset(db_id: int) -> int:
    existing = api("GET", "/api/v1/dataset/?q=(page_size:100)")
    for row in existing.get("result", []):
        if row.get("table_name") == DATASET_NAME:
            ds_id = row["id"]
            api("PUT", f"/api/v1/dataset/{ds_id}", json={"sql": CLEAN_SQL})
            return ds_id
    body = {
        "database": db_id,
        "table_name": DATASET_NAME,
        "sql": CLEAN_SQL,
        "is_managed_externally": False,
    }
    return api("POST", "/api/v1/dataset/", json=body)["id"]


def refresh_columns(ds_id: int) -> None:
    try:
        api("PUT", f"/api/v1/dataset/{ds_id}/refresh")
    except Exception as e:
        print(f"  (refresh_columns warned: {e})")


# ---------- Charts ----------

def m(sql: str, label: str) -> dict:
    return {
        "expressionType": "SQL",
        "sqlExpression": sql,
        "label": label,
        "optionName": f"metric_{uuid.uuid4().hex[:8]}",
    }


_chart_index: dict[tuple[int, str], int] = {}    # (ds_id, slice_name) -> id
_id_to_name: dict[int, str] = {}                  # id -> slice_name

def _refresh_chart_index() -> None:
    _chart_index.clear()
    _id_to_name.clear()
    page = 0
    while True:
        r = api("GET", f"/api/v1/chart/?q=(page:{page},page_size:100)")
        for row in r.get("result", []):
            cid = row["id"]
            sn = row["slice_name"]
            _id_to_name[cid] = sn
            # datasource_id may or may not be in list response — fetch detail if missing
            ds = row.get("datasource_id")
            if ds is None:
                try:
                    ds = api("GET", f"/api/v1/chart/{cid}")["result"].get("datasource_id")
                except Exception:
                    ds = None
            if ds is not None:
                _chart_index[(ds, sn)] = cid
        if len(r.get("result", [])) < 100:
            break
        page += 1


def create_chart(name: str, ds_id: int, viz_type: str, params: dict) -> int:
    """Charts are matched by (dataset_id, slice_name) — so two groups can
    share the same chart titles, each chart linked to its own dataset."""
    if not _chart_index:
        _refresh_chart_index()
    key = (ds_id, name)
    body = {
        "slice_name": name,
        "viz_type": viz_type,
        "datasource_id": ds_id,
        "datasource_type": "table",
        "params": json.dumps(params),
    }
    if key in _chart_index:
        cid = _chart_index[key]
        api("PUT", f"/api/v1/chart/{cid}", json=body)
        _id_to_name[cid] = name
        return cid
    cid = api("POST", "/api/v1/chart/", json=body)["id"]
    _chart_index[key] = cid
    _id_to_name[cid] = name
    return cid


def chart_big_number(
    name: str, ds_id: int, subheader: str, metric_sql: str,
    number_format: str = "SMART_NUMBER",
) -> int:
    params = {
        "datasource": f"{ds_id}__table",
        "viz_type": "big_number_total",
        "metric": m(metric_sql, subheader),
        "adhoc_filters": [],
        "header_font_size": 0.32,
        "subheader_font_size": 0.13,
        "y_axis_format": number_format,
        "time_format": "smart_date",
        "subheader": subheader,
    }
    return create_chart(name, ds_id, "big_number_total", params)


def chart_pie(
    name: str, ds_id: int, dimension: str,
    metric_label: str = "Проекты",
    metric_sql: str = "COUNT(*)",
    number_format: str = "SMART_NUMBER",
    hide_nulls: bool = True,
) -> int:
    pie_filters: list[dict] = []
    if hide_nulls:
        pie_filters.append({
            "expressionType": "SQL", "clause": "WHERE",
            "sqlExpression": f"{dimension} IS NOT NULL AND TRIM(CAST({dimension} AS VARCHAR)) NOT IN ('', '-', '#NAME?', 'N/A')",
        })
    params = {
        "datasource": f"{ds_id}__table",
        "viz_type": "pie",
        "groupby": [dimension],
        "metric": m(metric_sql, metric_label),
        "adhoc_filters": pie_filters,
        "row_limit": 50,
        "sort_by_metric": True,
        "color_scheme": "supersetColors",
        "show_legend": True,
        "legendType": "scroll",
        "legendOrientation": "right",
        "label_type": "key_value_percent",
        "number_format": number_format,
        "show_labels": True,
        "labels_outside": True,
        "outerRadius": 70,
        "donut": True,
        "innerRadius": 30,
    }
    return create_chart(name, ds_id, "pie", params)


def chart_bar(
    name: str, ds_id: int, dimension: str,
    metric_sql: str | list[tuple[str, str]],
    metric_label: str = "Значение",
    horizontal: bool = False,
    row_limit: int = 15,   # top-N by metric; was 50
    filters: list[dict] | None = None,
    y_axis_format: str = "SMART_NUMBER",
) -> int:
    if isinstance(metric_sql, list):
        metrics = [m(sql, lbl) for sql, lbl in metric_sql]
        # For multi-metric bars, sort by the first metric
        timeseries_limit_metric = metrics[0]
    else:
        metrics = [m(metric_sql, metric_label)]
        timeseries_limit_metric = metrics[0]
    params = {
        "datasource": f"{ds_id}__table",
        "viz_type": "dist_bar",
        "metrics": metrics,
        "groupby": [dimension],
        "adhoc_filters": filters or [],
        "row_limit": row_limit,
        "order_desc": True,
        "timeseries_limit_metric": timeseries_limit_metric,
        "color_scheme": "supersetColors",
        "show_legend": len(metrics) > 1,
        "rich_tooltip": True,
        "y_axis_format": y_axis_format,
        "bar_stacked": False,
        "show_value": True,
        "orientation": "horizontal" if horizontal else "vertical",
    }
    return create_chart(name, ds_id, "dist_bar", params)


def chart_table(
    name: str, ds_id: int,
    columns: list[str],
    filters: list[dict] | None = None,
    row_limit: int = 100,
) -> int:
    params = {
        "datasource": f"{ds_id}__table",
        "viz_type": "table",
        "query_mode": "raw",
        "all_columns": columns,
        "adhoc_filters": filters or [],
        "row_limit": row_limit,
        "table_timestamp_format": "smart_date",
        "page_length": 25,
        "include_search": True,
        "show_cell_bars": True,
        "color_pn": True,
        "align_pn": False,
    }
    return create_chart(name, ds_id, "table", params)


# ---------- Dashboards ----------

def ensure_dashboard(title: str, slug: str | None = None) -> int:
    """Look up by slug first (survives UI title renames), then by title."""
    existing = api("GET", "/api/v1/dashboard/?q=(page_size:100)")
    if slug:
        for row in existing.get("result", []):
            if row.get("slug") == slug:
                return row["id"]
    for row in existing.get("result", []):
        if row.get("dashboard_title") == title:
            return row["id"]
    body: dict = {"dashboard_title": title, "published": True}
    if slug:
        body["slug"] = slug
    return api("POST", "/api/v1/dashboard/", json=body)["id"]


def make_filter(name: str, column: str, ds_id: int,
                multi: bool = True,
                default_first: bool = False) -> dict:
    fid = f"NATIVE_FILTER-{uuid.uuid5(uuid.NAMESPACE_DNS, name).hex[:10]}"
    return {
        "id": fid,
        "name": name,
        "filterType": "filter_select",
        "targets": [{"datasetId": ds_id, "column": {"name": column}}],
        "controlValues": {
            "enableEmptyFilter": False,
            "defaultToFirstItem": default_first,
            "inverseSelection": False,
            "multiSelect": multi,
            "searchAllOptions": False,
        },
        "defaultDataMask": {"extraFormData": {}, "filterState": {}, "ownState": {}},
        "cascadeParentIds": [],
        "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        "type": "NATIVE_FILTER",
        "description": "",
    }


def _row(pos: dict, parents: list[str], row_idx: str,
         items: list[tuple], chart_ids: dict[str, int]) -> str:
    """Add a single ROW with the listed items.

    items: list of either
      ("chart", key, w, h)
      ("markdown", w, h, code)
    Returns the row id added.
    """
    row_id = f"ROW-{row_idx}"
    child_ids: list[str] = []
    for ci, item in enumerate(items):
        kind = item[0]
        if kind == "chart":
            _, key, w, h = item
            chart_id = chart_ids[key]
            cid = f"CHART-{row_idx}-{ci}"
            pos[cid] = {
                "id": cid, "type": "CHART",
                "meta": {
                    "chartId": chart_id, "width": w, "height": h,
                    "sliceName": _id_to_name.get(chart_id, key),
                    "uuid": str(uuid.uuid4()),
                },
                "children": [],
                "parents": parents + [row_id],
            }
            child_ids.append(cid)
        elif kind == "markdown":
            _, w, h, code = item
            mid = f"MARKDOWN-{row_idx}-{ci}"
            pos[mid] = {
                "id": mid, "type": "MARKDOWN",
                "meta": {"width": w, "height": h, "code": code},
                "children": [],
                "parents": parents + [row_id],
            }
            child_ids.append(mid)
    pos[row_id] = {
        "id": row_id, "type": "ROW",
        "meta": {"background": "BACKGROUND_TRANSPARENT"},
        "children": child_ids,
        "parents": parents,
    }
    return row_id


def build_position_tabbed(
    chart_ids: dict[str, int],
    tabs: list[tuple[str, list[list[tuple]]]],
    dash_title: str,
) -> dict:
    """Position JSON with a TABS layout.

    tabs: [(tab_name, [row, row, ...]), ...]
    Each row is a list of items per `_row()`.
    """
    pos: dict[str, Any] = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "meta": {},
                    "children": ["GRID_ID"], "parents": []},
        "GRID_ID": {"id": "GRID_ID", "type": "GRID", "meta": {},
                    "children": ["TABS-MAIN"], "parents": ["ROOT_ID"]},
        "HEADER_ID": {"id": "HEADER_ID", "type": "HEADER",
                      "meta": {"text": dash_title},
                      "children": [], "parents": ["ROOT_ID"]},
        "TABS-MAIN": {
            "id": "TABS-MAIN", "type": "TABS", "meta": {},
            "children": [], "parents": ["ROOT_ID", "GRID_ID"],
        },
    }
    tab_ids: list[str] = []
    for ti, (tab_name, rows) in enumerate(tabs):
        tab_id = f"TAB-{ti}"
        tab_parents = ["ROOT_ID", "GRID_ID", "TABS-MAIN"]
        row_ids: list[str] = []
        for ri, row_items in enumerate(rows):
            row_idx = f"{ti}-{ri}"
            rid = _row(pos, tab_parents + [tab_id], row_idx, row_items, chart_ids)
            row_ids.append(rid)
        pos[tab_id] = {
            "id": tab_id, "type": "TAB",
            "meta": {"text": tab_name, "defaultText": "Tab", "placeholder": "Tab"},
            "children": row_ids,
            "parents": tab_parents,
        }
        tab_ids.append(tab_id)
    pos["TABS-MAIN"]["children"] = tab_ids
    return pos


def build_position(chart_ids: dict[str, int], rows: list[list[tuple[str, int, int]]],
                   dash_title: str) -> dict:
    """Flat layout (no tabs). Accepts the older row format with (key, w, h) tuples."""
    converted = [
        [("chart", key, w, h) for key, w, h in row]
        for row in rows
    ]
    return build_position_tabbed(chart_ids, [("Дашборд", converted)], dash_title)


def update_dashboard(
    dash_id: int,
    chart_ids: dict[str, int],
    layout,
    title: str,
    filters: list[dict],
    cross_filters: bool = True,
    tabbed: bool = False,
    color_scheme: str = "modernSunset",
    slug: str | None = None,
) -> None:
    for cid in chart_ids.values():
        try:
            cur = api("GET", f"/api/v1/chart/{cid}")["result"]
            existing_dash = [d["id"] for d in cur.get("dashboards", [])]
            if dash_id not in existing_dash:
                api("PUT", f"/api/v1/chart/{cid}",
                    json={"dashboards": existing_dash + [dash_id]})
        except Exception as e:
            print(f"  (chart {cid} dashboard attach warn: {e})")

    if tabbed:
        pos = build_position_tabbed(chart_ids, layout, title)
    else:
        pos = build_position(chart_ids, layout, title)
    json_metadata = {
        "color_scheme": color_scheme,
        "label_colors": {
            "В работе": "#1f9d55",
            "Приостановлено": "#f6993f",
            "Не начато": "#8795a1",
            "Завершено": "#3490dc",
            "Красный": "#e3342f",
            "Жёлтый": "#ffed4a",
            "Зелёный": "#38c172",
        },
        "shared_label_colors": {},
        "cross_filters_enabled": cross_filters,
        "native_filter_configuration": filters,
        "global_chart_configuration": {
            "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
            "chartsInScope": list(chart_ids.values()),
        },
        "default_filters": "{}",
        "refresh_frequency": 0,
    }
    put_body = {
        "position_json": json.dumps(pos),
        "json_metadata": json.dumps(json_metadata),
        "css": brand_css(),
        "published": True,
    }
    if slug:
        put_body["slug"] = slug
    api("PUT", f"/api/v1/dashboard/{dash_id}", json=put_body)


# ---------- Build: portfolio dashboard ----------

def build_portfolio(ds_id: int) -> None:
    print("building charts for portfolio dashboard…")
    c: dict[str, int] = {}

    # ===== KPI ROW 1: portfolio status =====
    c["kpi_projects_total"]  = chart_big_number("Всего проектов", ds_id, "Всего", "COUNT(*)")
    c["kpi_projects_active"] = chart_big_number("В работе", ds_id, "В работе",
        "SUM(CASE WHEN status = 'В работе' THEN 1 ELSE 0 END)")
    c["kpi_projects_paused"] = chart_big_number("Приостановлено", ds_id, "Приостановлено",
        "SUM(CASE WHEN status = 'Приостановлено' THEN 1 ELSE 0 END)")
    c["kpi_budget_total"]    = chart_big_number(f"Совокупный бюджет (тыс. {CURRENCY})", ds_id, f"тыс. {CURRENCY}",
        "SUM(budget_total)")

    # ===== KPI ROW 2: financials =====
    c["kpi_revenue_total"]   = chart_big_number(f"Σ Выручка (тыс. {CURRENCY})", ds_id, f"тыс. {CURRENCY}",
        "SUM(revenue_fact)")
    c["kpi_ar_total"]        = chart_big_number(f"Σ Дебиторка (тыс. {CURRENCY})", ds_id, f"тыс. {CURRENCY}",
        "SUM(ar)")
    c["kpi_ap_overdue"]      = chart_big_number(f"Σ Кредиторка просрочка (тыс. {CURRENCY})", ds_id, f"тыс. {CURRENCY}",
        "SUM(ap_overdue)")
    c["kpi_remaining"]       = chart_big_number(f"Σ Остаток освоения (тыс. {CURRENCY})", ds_id, f"тыс. {CURRENCY}",
        "SUM(remaining_to_complete)")

    # ===== KPI ROW 3: risk & safety =====
    c["kpi_risks_active"]    = chart_big_number("Σ Активных рисков", ds_id, "рисков",
        "SUM(active_risks)")
    c["kpi_risks_impact"]    = chart_big_number(f"Σ Финэффект рисков (тыс. {CURRENCY})", ds_id, f"тыс. {CURRENCY}",
        "SUM(risk_financial_impact)")
    c["kpi_safety"]          = chart_big_number("Σ Инциденты ТБ", ds_id, "инцидентов",
        "SUM(safety_incidents)")
    c["kpi_downtime"]        = chart_big_number("Σ Простои (часы)", ds_id, "часов",
        "SUM(downtime_hours)")

    # ===== Cashflow KPIs =====
    c["kpi_expected_receipts"]  = chart_big_number(
        f"Σ Ожид. поступления (тыс. {CURRENCY})", ds_id, f"тыс. {CURRENCY}",
        "SUM(expected_receipts)")
    c["kpi_guarantee_retention"] = chart_big_number(
        f"Σ Гарантийное удержание (тыс. {CURRENCY})", ds_id, f"тыс. {CURRENCY}",
        "SUM(guarantee_retention)")

    # ===== Production KPIs =====
    c["kpi_avg_progress"]     = chart_big_number(
        "Средний прогресс факт", ds_id, "% факт",
        "AVG(progress_fact_pct)", number_format=".1%")
    c["kpi_avg_productivity"] = chart_big_number(
        "Средняя производительность", ds_id, "% произв.",
        "AVG(productivity_pct)", number_format=".1%")

    # ===== Safety / regulatory KPIs =====
    c["kpi_weather_downtime"] = chart_big_number(
        "Σ Погодные простои (дни)", ds_id, "дней",
        "SUM(weather_downtime)")
    c["kpi_penalties"]        = chart_big_number(
        f"Σ Потенциальные штрафы (тыс. {CURRENCY})", ds_id, f"тыс. {CURRENCY}",
        "SUM(potential_penalties)")
    c["kpi_supply_issues"]    = chart_big_number(
        "Срыв сроков поставок (проектов)", ds_id, "проектов",
        "SUM(CASE WHEN supply_issues IS NOT NULL AND supply_issues != '' THEN 1 ELSE 0 END)")
    c["kpi_shareholder_decisions"] = chart_big_number(
        "Решения акционера (проектов)", ds_id, "проектов",
        "SUM(CASE WHEN shareholder_decision IS NOT NULL AND shareholder_decision != '' THEN 1 ELSE 0 END)")

    # ===== Visual section: portfolio =====
    c["pie_status"]      = chart_pie("Статусы проектов", ds_id, "status")
    c["pie_budget_status"] = chart_pie(
        f"Бюджет по статусам (тыс. {CURRENCY})", ds_id, "status",
        metric_label="Бюджет", metric_sql="SUM(budget_total)",
    )
    c["bar_curator_workload"] = chart_bar(
        "Загрузка кураторов (проектов)", ds_id, "curator_client",
        "COUNT(*)", "Проектов",
        horizontal=True, row_limit=30,
        filters=[{"expressionType": "SQL", "clause": "WHERE",
                  "sqlExpression": "curator_client IS NOT NULL AND curator_client != ''"}],
    )

    # ===== Safety / regulatory visuals =====
    c["bar_safety_per_project"] = chart_bar(
        "Инциденты ТБ по проектам", ds_id, "project_short",
        "SUM(safety_incidents)", "инцидентов",
        horizontal=True, row_limit=40,
        filters=[{"expressionType": "SQL", "clause": "WHERE",
                  "sqlExpression": "safety_incidents IS NOT NULL AND safety_incidents > 0"}],
    )
    c["pie_incident_types"] = chart_pie(
        "Типы инцидентов", ds_id, "incident_type",
    )
    c["table_safety_details"] = chart_table(
        "Нарушения и принятые меры", ds_id,
        columns=["project", "safety_incidents", "incident_type",
                 "safety_violations", "safety_measures"],
    )

    c["pie_permit_status"]    = chart_pie("Статус разрешений", ds_id, "permit_status")
    c["pie_expertise_status"] = chart_pie("Статус экспертиз", ds_id, "expertise_status")
    c["table_supply"] = chart_table(
        "Срыв сроков поставок", ds_id,
        columns=["project", "supply_issues"],
        filters=[{"expressionType": "SQL", "clause": "WHERE",
                  "sqlExpression": "supply_issues IS NOT NULL AND TRIM(CAST(supply_issues AS VARCHAR)) NOT IN ('', '-', 'N/A')"}],
    )
    c["table_regulatory"] = chart_table(
        "Разрешения и регуляторные риски", ds_id,
        columns=["project", "permit_status", "expertise_status",
                 "regulatory_risks", "potential_penalties"],
    )

    # ===== Visual section: financials =====
    c["bar_budget"] = chart_bar(
        f"Бюджет проектов (тыс. {CURRENCY})", ds_id, "project_short",
        "SUM(budget_total)", f"тыс. {CURRENCY}",
        horizontal=True, row_limit=30,
    )
    c["bar_revenue_vs_budget"] = chart_bar(
        f"Бюджет vs Выручка (тыс. {CURRENCY})", ds_id, "project_short",
        [("SUM(budget_total)", "Бюджет"),
         ("SUM(revenue_fact)", "Выручка")],
        horizontal=True, row_limit=30,
    )
    c["bar_budget_used"] = chart_bar(
        "Освоение бюджета", ds_id, "project_short",
        "AVG(budget_used_pct)", "% освоения",
        horizontal=True, row_limit=30, y_axis_format=".1%",
    )
    c["bar_progress"] = chart_bar(
        "Прогресс СМР факт", ds_id, "project_short",
        "AVG(progress_fact_pct)", "% факт",
        horizontal=True, row_limit=30, y_axis_format=".1%",
        filters=[{"expressionType": "SQL", "clause": "WHERE",
                  "sqlExpression": "progress_fact_pct IS NOT NULL"}],
    )

    # ===== Visual section: schedule & risk =====
    c["bar_dev"] = chart_bar(
        "Отклонение по срокам (дни)", ds_id, "project_short",
        "AVG(schedule_dev_days)", "Дни",
        horizontal=True, row_limit=30,
        filters=[{"expressionType": "SQL", "clause": "WHERE",
                  "sqlExpression": "schedule_dev_days IS NOT NULL"}],
    )
    c["bar_risks"] = chart_bar(
        "Активные риски по проектам", ds_id, "project_short",
        "SUM(active_risks)", "Рисков",
        horizontal=True, row_limit=30,
        filters=[{"expressionType": "SQL", "clause": "WHERE",
                  "sqlExpression": "active_risks IS NOT NULL AND active_risks > 0"}],
    )

    # ===== Visual section: operational =====
    c["bar_productivity"] = chart_bar(
        "Производительность (%)", ds_id, "project_short",
        "AVG(productivity_pct)", "% производ.",
        horizontal=True, row_limit=30, y_axis_format=".1%",
        filters=[{"expressionType": "SQL", "clause": "WHERE",
                  "sqlExpression": "productivity_pct IS NOT NULL"}],
    )
    c["bar_downtime"] = chart_bar(
        "Простои (часы)", ds_id, "project_short",
        "SUM(downtime_hours)", "часов",
        horizontal=True, row_limit=30,
        filters=[{"expressionType": "SQL", "clause": "WHERE",
                  "sqlExpression": "downtime_hours IS NOT NULL AND downtime_hours > 0"}],
    )

    # ===== Registry =====
    c["table_registry"] = chart_table(
        "Реестр проектов", ds_id,
        columns=[
            "project", "status", "stage", "rag",
            "plan_end", "fact_end", "schedule_dev_days",
            "progress_plan_pct", "progress_fact_pct",
            "budget_total", "budget_used_pct",
            "active_risks", "safety_incidents",
        ],
    )

    # ===== Tabbed layout =====
    KPI_H = 20      # readable KPI cards
    CHART_H = 55    # bar/pie chart
    TABLE_H = 60    # registry table
    MD_H = 5        # section subheader
    BRAND_H = 10    # banner row with logo

    md_intro = brand_header_md(
        "Портфель проектов · еженедельный отчёт · "
        "Источник: Google Sheets (живая ссылка)"
    )

    # Widths in Superset's 12-column grid: 12=full, 6=half, 4=third, 3=quarter.
    # Bars are full-width to give project labels enough horizontal room.
    tabs = [
        ("Обзор", [
            [("markdown", 12, BRAND_H, md_intro)],
            [("chart", "kpi_projects_total", 3, KPI_H),
             ("chart", "kpi_projects_active", 3, KPI_H),
             ("chart", "kpi_projects_paused", 3, KPI_H),
             ("chart", "kpi_budget_total",    3, KPI_H)],
            [("chart", "pie_status",       6, CHART_H),
             ("chart", "pie_budget_status", 6, CHART_H)],
            [("chart", "bar_curator_workload", 12, CHART_H)],
        ]),
        ("Финансы", [
            [("markdown", 12, MD_H, "### Финансы")],
            [("chart", "kpi_revenue_total",        3, KPI_H),
             ("chart", "kpi_ar_total",             3, KPI_H),
             ("chart", "kpi_ap_overdue",           3, KPI_H),
             ("chart", "kpi_remaining",            3, KPI_H)],
            [("chart", "kpi_expected_receipts",    6, KPI_H),
             ("chart", "kpi_guarantee_retention",  6, KPI_H)],
            [("chart", "bar_budget",            12, CHART_H)],
            [("chart", "bar_revenue_vs_budget", 12, CHART_H)],
            [("chart", "bar_budget_used",       12, CHART_H)],
        ]),
        ("Производство и сроки", [
            [("markdown", 12, MD_H, "### Производство и сроки")],
            [("chart", "kpi_downtime",         4, KPI_H),
             ("chart", "kpi_avg_progress",     4, KPI_H),
             ("chart", "kpi_avg_productivity", 4, KPI_H)],
            [("chart", "bar_progress",     12, CHART_H)],
            [("chart", "bar_productivity", 12, CHART_H)],
            [("chart", "bar_dev",          12, CHART_H)],
            [("chart", "bar_downtime",     12, CHART_H)],
        ]),
        ("Риски", [
            [("markdown", 12, MD_H, "### Риски и безопасность")],
            [("chart", "kpi_risks_active", 4, KPI_H),
             ("chart", "kpi_risks_impact", 4, KPI_H),
             ("chart", "kpi_safety",       4, KPI_H)],
            [("chart", "bar_risks", 12, CHART_H)],
        ]),
        ("ТБ и охрана труда", [
            [("markdown", 12, MD_H, "### Безопасность и охрана труда")],
            [("chart", "kpi_safety",            4, KPI_H),
             ("chart", "kpi_weather_downtime",  4, KPI_H),
             ("chart", "kpi_downtime",          4, KPI_H)],
            [("chart", "bar_safety_per_project", 12, CHART_H)],
            [("chart", "pie_incident_types",     12, CHART_H)],
            [("chart", "table_safety_details",   12, TABLE_H)],
        ]),
        ("Регуляторика и поставки", [
            [("markdown", 12, MD_H, "### Разрешения, экспертизы, поставки")],
            [("chart", "kpi_penalties",              4, KPI_H),
             ("chart", "kpi_supply_issues",          4, KPI_H),
             ("chart", "kpi_shareholder_decisions",  4, KPI_H)],
            [("chart", "pie_permit_status",    6, CHART_H),
             ("chart", "pie_expertise_status", 6, CHART_H)],
            [("chart", "table_regulatory", 12, TABLE_H)],
            [("chart", "table_supply", 12, TABLE_H)],
        ]),
        ("Реестр", [
            [("markdown", 12, MD_H,
              "### Полный реестр проектов\n"
              "Кликните по строке для cross-filter других вкладок.")],
            [("chart", "table_registry", 12, TABLE_H)],
        ]),
    ]

    # ===== Filters =====
    filters = [
        make_filter("Проект", "project", ds_id, multi=True),
        make_filter("Статус", "status", ds_id, multi=True),
        make_filter("Стадия", "stage", ds_id, multi=True),
        make_filter("RAG", "rag", ds_id, multi=True),
        make_filter("Куратор Заказчика", "curator_client", ds_id, multi=True),
    ]

    print("creating/updating portfolio dashboard…")
    slug = f"portfolio-{DASH_SLUG_SUFFIX}"
    dash_id = ensure_dashboard(DASH_PORTFOLIO, slug=slug)
    update_dashboard(dash_id, c, tabs, DASH_PORTFOLIO, filters,
                     cross_filters=True, tabbed=True, slug=slug)
    print(f"  portfolio dash_id={dash_id}  →  {BASE}/superset/dashboard/{dash_id}/")


# ---------- Build: project deep-dive ----------

def build_project(ds_id: int) -> None:
    print("building charts for project deep-dive…")
    c: dict[str, int] = {}

    # KPIs row 1: status & schedule
    c["dd_kpi_budget"]    = chart_big_number(f"Бюджет (тыс. {CURRENCY})", ds_id, f"тыс. {CURRENCY}", "SUM(budget_total)")
    c["dd_kpi_revenue"]   = chart_big_number(f"Выручка (тыс. {CURRENCY})", ds_id, f"тыс. {CURRENCY}", "SUM(revenue_fact)")
    c["dd_kpi_remaining"] = chart_big_number(f"Остаток освоения (тыс. {CURRENCY})", ds_id, f"тыс. {CURRENCY}",
        "SUM(remaining_to_complete)")
    c["dd_kpi_used"]      = chart_big_number("Освоение бюджета", ds_id, "освоено",
        "AVG(budget_used_pct)", number_format=".1%")

    # KPIs row 2: progress & quality
    c["dd_kpi_progress"]     = chart_big_number("Прогресс факт", ds_id, "% факт",
        "AVG(progress_fact_pct)", number_format=".1%")
    c["dd_kpi_productivity"] = chart_big_number("Производительность", ds_id, "произв.",
        "AVG(productivity_pct)", number_format=".1%")
    c["dd_kpi_dev_days"]     = chart_big_number("Отклонение (дни)", ds_id, "дни",
        "AVG(schedule_dev_days)")
    c["dd_kpi_downtime"]     = chart_big_number("Простои (ч)", ds_id, "часов",
        "SUM(downtime_hours)")

    # KPIs row 3: financials & risk
    c["dd_kpi_ar"]      = chart_big_number(f"Дебиторка (тыс. {CURRENCY})", ds_id, f"тыс. {CURRENCY}", "SUM(ar)")
    c["dd_kpi_ap"]      = chart_big_number(f"Кредиторка просрочка (тыс. {CURRENCY})", ds_id, f"тыс. {CURRENCY}", "SUM(ap_overdue)")
    c["dd_kpi_risks"]   = chart_big_number("Активные риски", ds_id, "рисков", "SUM(active_risks)")
    c["dd_kpi_safety"]  = chart_big_number("Инциденты ТБ", ds_id, "инцид.", "SUM(safety_incidents)")

    # Tables
    c["dd_table_schedule"] = chart_table(
        "График и ответственные", ds_id,
        columns=[
            "project", "contract", "status", "stage", "rag",
            "plan_start", "plan_end", "fact_start", "fact_end",
            "schedule_dev_days",
            "curator_client", "curator_contractor", "site_lead",
        ],
    )
    c["dd_table_delays"] = chart_table(
        "Причины задержек и риски", ds_id,
        columns=["project", "delay_reasons", "risk_description",
                 "risk_financial_impact", "active_risks"],
    )
    c["dd_table_resources"] = chart_table(
        "Ресурсы и подряд", ds_id,
        columns=[
            "project", "subcontractor", "subcontractor_status",
            "active_contractors", "equipment", "equipment_status",
            "labor_fact", "labor_required", "fuel_costs",
        ],
    )
    c["dd_table_safety"] = chart_table(
        "ТБ и простои", ds_id,
        columns=["project", "safety_incidents", "safety_text",
                 "downtime_hours", "downtime_reasons"],
    )
    c["dd_table_legal"] = chart_table(
        "Юридический статус и комментарии", ds_id,
        columns=["project", "legal_topic", "legal_status",
                 "legal_comment", "notes"],
    )

    KPI_H = 20
    TABLE_H = 50
    MD_H = 5
    BRAND_H = 10

    md_brand = brand_header_md(
        "Карточка проекта · детальный разрез · "
        "Выберите проект в фильтре слева"
    )

    # Widths in Superset's 12-column grid.
    tabs = [
        ("Обзор проекта", [
            [("markdown", 12, BRAND_H, md_brand)],
            [("chart", "dd_kpi_budget",    3, KPI_H),
             ("chart", "dd_kpi_revenue",   3, KPI_H),
             ("chart", "dd_kpi_remaining", 3, KPI_H),
             ("chart", "dd_kpi_used",      3, KPI_H)],
            [("chart", "dd_kpi_progress",     3, KPI_H),
             ("chart", "dd_kpi_productivity", 3, KPI_H),
             ("chart", "dd_kpi_dev_days",     3, KPI_H),
             ("chart", "dd_kpi_downtime",     3, KPI_H)],
            [("chart", "dd_kpi_ar",     3, KPI_H),
             ("chart", "dd_kpi_ap",     3, KPI_H),
             ("chart", "dd_kpi_risks",  3, KPI_H),
             ("chart", "dd_kpi_safety", 3, KPI_H)],
            [("chart", "dd_table_schedule", 12, TABLE_H)],
        ]),
        ("Задержки и риски", [
            [("markdown", 12, MD_H, "### Причины задержек и реестр рисков")],
            [("chart", "dd_table_delays", 12, TABLE_H + 10)],
        ]),
        ("Ресурсы и подряд", [
            [("markdown", 12, MD_H, "### Субподряд, техника, трудовые ресурсы")],
            [("chart", "dd_table_resources", 12, TABLE_H + 10)],
        ]),
        ("ТБ и простои", [
            [("markdown", 12, MD_H, "### Безопасность и простои")],
            [("chart", "dd_table_safety", 12, TABLE_H + 10)],
        ]),
        ("Юридические вопросы", [
            [("markdown", 12, MD_H, "### Юридический статус и общие примечания")],
            [("chart", "dd_table_legal", 12, TABLE_H + 10)],
        ]),
    ]

    filters = [
        make_filter("Проект", "project", ds_id, multi=False, default_first=True),
    ]

    print("creating/updating project deep-dive dashboard…")
    slug = f"project-{DASH_SLUG_SUFFIX}"
    dash_id = ensure_dashboard(DASH_PROJECT, slug=slug)
    update_dashboard(dash_id, c, tabs, DASH_PROJECT, filters,
                     cross_filters=False, tabbed=True, slug=slug)
    print(f"  project dash_id={dash_id}  →  {BASE}/superset/dashboard/{dash_id}/")


# ---------- Main ----------

def main() -> None:
    ap = argparse.ArgumentParser(
        description="Provision Superset dashboards from a Google Sheet template.",
    )
    ap.add_argument(
        "--group", default=os.getenv("GROUP", ""),
        help='Human-facing group label; appended to dataset & dashboard names '
             '(e.g. "Хайленд Голд"). Empty = default group.',
    )
    ap.add_argument(
        "--sheet-url", default=os.getenv("SHEET_URL", DEFAULT_SHEET_URL),
        help="Public Google Sheet URL (must be 'anyone with link can view').",
    )
    ap.add_argument(
        "--schema", choices=["ru", "en"], default=os.getenv("SCHEMA", "ru"),
        help="ru = sheet uses Russian-only headers (default). "
             "en = sheet has English IDs in row 1 + Russian labels in row 2.",
    )
    ap.add_argument("--brand-name", default=os.getenv("BRAND_NAME", "Dashboards"),
                    help='Brand name shown in dashboard header (e.g. "NES Dashboard").')
    ap.add_argument("--brand-logo", default=os.getenv("BRAND_LOGO", ""),
                    help='URL or path to brand logo image. Empty = text-only.')
    ap.add_argument("--brand-color", default=os.getenv("BRAND_COLOR", "#1f2937"),
                    help='Brand accent color (text + underline). Hex.')
    ap.add_argument("--brand-bg", default=os.getenv("BRAND_BG", "#0F766E"),
                    help='Background color for text-only logo badge. Hex.')
    ap.add_argument("--dash-slug", default=os.getenv("DASH_SLUG", ""),
                    help='Stable URL slug suffix (e.g. "nes" or "ostara"). '
                         'Dashboards get slug "portfolio-<suffix>" and "project-<suffix>". '
                         'Re-runs match on slug, so renaming the title in the UI is safe.')
    ap.add_argument("--currency", default=os.getenv("CURRENCY", "₽"),
                    help='Currency symbol shown in financial labels. '
                         '"₽" (default), "₸" tenge, "$", "€" etc.')
    args = ap.parse_args()

    apply_group(args.group, args.sheet_url, args.schema)
    apply_branding(args.brand_name, args.brand_logo, args.brand_color, args.brand_bg,
                   args.dash_slug or None, args.currency)
    print(f"group  = {GROUP_LABEL or '(default)'}")
    print(f"schema = {SCHEMA}")
    print(f"sheet  = {SHEET_URL}")
    print(f"brand  = {BRAND_NAME}  color={BRAND_COLOR}  logo={BRAND_LOGO_URL or '(text)'}")
    print(f"slugs  = portfolio-{DASH_SLUG_SUFFIX}, project-{DASH_SLUG_SUFFIX}")
    print(f"dataset= {DATASET_NAME}")
    print(f"dash 1 = {DASH_PORTFOLIO}")
    print(f"dash 2 = {DASH_PROJECT}")

    print("logging in…")
    login()

    print("ensuring database…")
    db_id = ensure_database()
    print(f"  db_id={db_id}")

    print("ensuring dataset (refreshing SQL)…")
    # Reset the cached chart index between groups so we don't reuse charts
    # owned by another group's dashboards.
    _chart_index.clear()
    ds_id = ensure_dataset(db_id)
    print(f"  ds_id={ds_id}")
    time.sleep(1)
    refresh_columns(ds_id)

    build_portfolio(ds_id)
    build_project(ds_id)

    print("\n✅ done.")


if __name__ == "__main__":
    main()
