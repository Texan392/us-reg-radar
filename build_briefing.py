import json
import re
import sys
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
INPUT_FILE = BASE_DIR / "summarized_us_regs.json"
OUTPUT_FILE = BASE_DIR / "briefing.html"


def detect_agency_badge(agency_name: str) -> tuple[str, str]:
    """기관명을 짧은 배지 코드(OSHA/BIS/EPA/DOE 등)와 표시용 이름으로 정리합니다."""
    raw = (agency_name or "").strip()
    lower = raw.lower()

    # 단어 경계(\b)를 사용해 'Department' 안의 'epa'가 EPA로 오인식되는 버그를 방지합니다.
    if "occupational safety" in lower or re.search(r"\bosha\b", lower):
        return ("OSHA", raw or "Occupational Safety and Health Administration")
    if "industry and security" in lower or "bureau of industry" in lower or re.search(r"\bbis\b", lower):
        return ("BIS", raw or "Bureau of Industry and Security")
    if "environmental protection" in lower or re.search(r"\bepa\b", lower):
        return ("EPA", raw or "Environmental Protection Agency")
    if "federal energy regulatory" in lower or re.search(r"\bferc\b", lower):
        return ("FERC", raw or "Federal Energy Regulatory Commission")
    if "energy department" in lower or "department of energy" in lower or re.search(r"\bdoe\b", lower):
        return ("DOE", raw or "Department of Energy")
    if "labor department" in lower or "department of labor" in lower:
        return ("DOL", raw or "Labor Department")
    if "commerce department" in lower or "department of commerce" in lower:
        return ("DOC", raw or "Commerce Department")

    short = raw[:18] + ("…" if len(raw) > 18 else "") if raw else "US GOV"
    return (short, raw or "U.S. Federal Agency")


def extract_agencies(item: dict) -> list[dict]:
    """agencies 필드가 문자열 리스트이든 딕셔너리 리스트이든 안전하게 파싱합니다."""
    raw_agencies = item.get("agencies") or item.get("agency") or []
    if isinstance(raw_agencies, str):
        raw_agencies = [raw_agencies]

    badges = []
    seen = set()
    for ag in raw_agencies:
        if isinstance(ag, dict):
            name = ag.get("name") or ag.get("raw_name") or ag.get("short_name") or ag.get("slug") or ""
        else:
            name = str(ag)
        code, full = detect_agency_badge(name)
        if code not in seen:
            seen.add(code)
            badges.append({"code": code, "full": full})

    # 하위 핵심 기관(OSHA/BIS)이 이미 잡혔다면 상위 부처(DOL/DOC) 배지는 생략해 깔끔하게 표시
    codes = {b["code"] for b in badges}
    if "OSHA" in codes:
        badges = [b for b in badges if b["code"] != "DOL"]
    if "BIS" in codes:
        badges = [b for b in badges if b["code"] != "DOC"]

    if not badges:
        badges.append({"code": "US GOV", "full": "U.S. Federal Register"})
    return badges


def normalize_summary_lines(value) -> list[str]:
    """요약이 문자열이든 리스트이든 깔끔한 줄 배열로 변환합니다."""
    if not value:
        return []
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    if isinstance(value, str):
        lines = [line.strip().lstrip("-•* ").strip() for line in value.splitlines()]
        lines = [line for line in lines if line]
        return lines if lines else [value.strip()]
    return [str(value).strip()]


def normalize_item(raw_item: dict, idx: int) -> dict:
    """AI 요약 스크립트마다 약간 다를 수 있는 JSON 키 이름을 통일합니다."""
    item = dict(raw_item) if isinstance(raw_item, dict) else {}

    # 만약 AI 분석 결과가 하위 딕셔너리(analysis, ai_summary 등)에 들어있으면 꺼내서 합침
    for nested_key in ("analysis", "ai_analysis", "ai_summary", "summary_result"):
        nested = item.get(nested_key)
        if isinstance(nested, dict):
            for k, v in nested.items():
                if k not in item or item[k] in (None, "", []):
                    item[k] = v

    title_en = (
        item.get("title")
        or item.get("title_en")
        or item.get("original_title")
        or f"Federal Register Document #{idx + 1}"
    )
    title_ko = (
        item.get("title_ko")
        or item.get("korean_title")
        or item.get("title_kr")
        or title_en
    )

    summary_ko = normalize_summary_lines(
        item.get("summary_ko") or item.get("korean_summary") or item.get("summary_kr")
    )
    summary_en = normalize_summary_lines(
        item.get("summary_en") or item.get("english_summary") or item.get("abstract")
    )

    raw_tags = item.get("industry_tags") or item.get("industries") or item.get("tags") or []
    if isinstance(raw_tags, str):
        raw_tags = [raw_tags]
    industry_tags = [str(t).strip().lower() for t in raw_tags if str(t).strip()]

    relevance = str(item.get("relevance") or "LOW").strip().upper()
    if relevance not in ("HIGH", "MEDIUM", "LOW"):
        relevance = "LOW"

    doc_type = str(item.get("type") or item.get("document_type") or "NOTICE").strip()

    return {
        "id": idx + 1,
        "title_en": str(title_en).strip(),
        "title_ko": str(title_ko).strip(),
        "summary_ko": summary_ko,
        "summary_en": summary_en,
        "agencies": extract_agencies(item),
        "industry_tags": industry_tags,
        "relevance": relevance,
        "type": doc_type,
        "publication_date": item.get("publication_date") or "",
        "effective_on": item.get("effective_on") or "",
        "comments_close_on": item.get("comments_close_on") or "",
        "html_url": item.get("html_url") or item.get("url") or "https://www.federalregister.gov/",
    }


def load_documents(path: Path) -> tuple[list[dict], str]:
    """summarized_us_regs.json을 읽어 문서 리스트와 면책 문구를 추출합니다."""
    if not path.exists():
        print(f"❌ 파일을 찾을 수 없습니다: {path}")
        print("   먼저 summarize_us_regs.py를 실행해 summarized_us_regs.json을 만들어 주세요.")
        sys.exit(1)

    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)

    disclaimer = ""
    raw_list = []

    if isinstance(data, list):
        raw_list = data
    elif isinstance(data, dict):
        disclaimer = str(
            data.get("disclaimer")
            or data.get("notice")
            or data.get("note")
            or ""
        ).strip()
        for key in ("documents", "items", "results", "regulations", "data", "summaries"):
            if isinstance(data.get(key), list):
                raw_list = data[key]
                break
        if not raw_list:
            for val in data.values():
                if isinstance(val, list):
                    raw_list = val
                    break

    docs = [normalize_item(doc, i) for i, doc in enumerate(raw_list)]
    return docs, disclaimer


def build_html(docs: list[dict], source_disclaimer: str) -> str:
    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M")
    # HTML <script> 태그 안에서 깨지지 않도록 안전하게 직렬화
    safe_json = json.dumps(docs, ensure_ascii=False).replace("</", "<\\/")
    safe_disclaimer = json.dumps(source_disclaimer, ensure_ascii=False).replace("</", "<\\/")

    template = r"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>US Regulatory Radar — 한국 제조·장비·전력 진출 대시보드</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <style>
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Apple SD Gothic Neo", "Pretendard", "Segoe UI", Roboto, sans-serif;
    }
    html {
      scroll-behavior: smooth;
    }
    @keyframes cardPulse {
      0% { box-shadow: 0 0 0 0 rgba(16, 185, 129, 0.55); border-color: #10b981; }
      70% { box-shadow: 0 0 0 10px rgba(16, 185, 129, 0); border-color: #10b981; }
      100% { box-shadow: 0 0 0 0 rgba(16, 185, 129, 0); }
    }
    .card-highlight {
      animation: cardPulse 1.6s ease-out;
    }
  </style>
</head>
<body class="bg-slate-50 text-slate-900 min-h-screen flex flex-col">

  <!-- 상단 헤더 -->
  <header class="bg-slate-950 text-white border-b border-slate-800 sticky top-0 z-30">
    <div class="max-w-6xl mx-auto px-4 py-3.5 flex flex-wrap items-center justify-between gap-3">
      <div class="flex items-center gap-3">
        <div class="w-9 h-9 rounded-xl bg-emerald-500 text-slate-950 font-black flex items-center justify-center text-sm shadow">
          US
        </div>
        <div>
          <div class="flex items-center gap-2 flex-wrap">
            <h1 id="header-title" class="text-base sm:text-lg font-bold tracking-tight">
              미국 규제 레이더 브리핑
            </h1>
            <span class="text-[11px] px-2 py-0.5 rounded-full bg-emerald-500/20 text-emerald-300 border border-emerald-500/30 font-semibold">
              Federal Register Live
            </span>
          </div>
          <p id="header-sub" class="text-xs text-slate-400">
            OSHA · BIS · EPA · DOE 공식 연방관보 기반 | 생성 시각: __GENERATED_AT__
          </p>
        </div>
      </div>

      <!-- 우측 컨트롤: 대시보드 토글 + 언어 전환 -->
      <div class="flex items-center gap-2">
        <button id="dashboard-toggle-btn" onclick="toggleDashboard()"
          class="px-3 py-1.5 rounded-xl bg-slate-900 hover:bg-slate-800 text-slate-200 border border-slate-700 text-xs font-semibold transition flex items-center gap-1.5">
          <span>📊</span>
          <span id="dashboard-toggle-label">대시보드 접기</span>
        </button>

        <div class="flex items-center gap-1 bg-slate-900 p-1 rounded-xl border border-slate-800 text-xs font-semibold">
          <button id="lang-ko" onclick="setLang('ko')" class="px-3 py-1.5 rounded-lg bg-emerald-500 text-slate-950 transition">
            한국어 보기
          </button>
          <button id="lang-en" onclick="setLang('en')" class="px-3 py-1.5 rounded-lg text-slate-300 hover:text-white transition">
            English
          </button>
        </div>
      </div>
    </div>
  </header>

  <!-- ==================== 대시보드 섹션 ==================== -->
  <section id="dashboard-section" class="bg-slate-100/80 border-b border-slate-200">
    <div class="max-w-6xl mx-auto px-4 py-5 space-y-4">

      <!-- 1행: 핵심 KPI 카드 4개 -->
      <div id="kpi-grid" class="grid grid-cols-2 lg:grid-cols-4 gap-3"></div>

      <!-- 2행: 기관별 현황 / 산업별 분포 / 주요 일정 타임라인 -->
      <div class="grid grid-cols-1 lg:grid-cols-12 gap-4">

        <!-- 기관별 · 문서유형 분포 -->
        <div class="lg:col-span-4 bg-white rounded-2xl border border-slate-200 p-4 shadow-sm flex flex-col justify-between">
          <div>
            <div class="flex items-center justify-between gap-2 mb-3">
              <h2 id="chart-agency-title" class="text-xs font-bold text-slate-800 uppercase tracking-wide">
                기관별 규제 현황
              </h2>
              <div class="flex items-center gap-2 text-[10px] text-slate-500">
                <span class="inline-flex items-center gap-1"><span class="w-2 h-2 rounded-full bg-blue-500"></span>Rule</span>
                <span class="inline-flex items-center gap-1"><span class="w-2 h-2 rounded-full bg-amber-400"></span>Proposed</span>
              </div>
            </div>
            <div id="agency-chart" class="space-y-2.5"></div>
          </div>
          <p id="chart-agency-hint" class="text-[11px] text-slate-400 mt-3 pt-2 border-t border-slate-100">
            기관 행을 클릭하면 해당 기관 문서만 필터링됩니다.
          </p>
        </div>

        <!-- 산업군별 영향 분포 -->
        <div class="lg:col-span-4 bg-white rounded-2xl border border-slate-200 p-4 shadow-sm flex flex-col justify-between">
          <div>
            <div class="flex items-center justify-between gap-2 mb-3">
              <h2 id="chart-industry-title" class="text-xs font-bold text-slate-800 uppercase tracking-wide">
                산업군별 영향 분포
              </h2>
              <span id="chart-industry-badge" class="text-[10px] px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 font-semibold">
                중복 태깅 포함
              </span>
            </div>
            <div id="industry-chart" class="space-y-2.5"></div>
          </div>
          <p id="chart-industry-hint" class="text-[11px] text-slate-400 mt-3 pt-2 border-t border-slate-100">
            산업군을 클릭하면 아래 브리핑 카드가 즉시 필터링됩니다.
          </p>
        </div>

        <!-- 주요 시행일 · 의견마감 타임라인 -->
        <div class="lg:col-span-4 bg-white rounded-2xl border border-slate-200 p-4 shadow-sm flex flex-col justify-between">
          <div>
            <div class="flex items-center justify-between gap-2 mb-3">
              <h2 id="timeline-title" class="text-xs font-bold text-slate-800 uppercase tracking-wide">
                주요 시행 · 의견마감 일정
              </h2>
              <span id="timeline-count-badge" class="text-[10px] px-2 py-0.5 rounded-full bg-rose-50 text-rose-700 font-semibold"></span>
            </div>
            <div id="deadline-timeline" class="space-y-2"></div>
          </div>
          <p id="timeline-hint" class="text-[11px] text-slate-400 mt-3 pt-2 border-t border-slate-100">
            일정을 클릭하면 해당 규제 요약 카드로 바로 이동합니다.
          </p>
        </div>

      </div>
    </div>
  </section>

  <!-- 필터 컨트롤 바 -->
  <section class="bg-white border-b border-slate-200 shadow-sm">
    <div class="max-w-6xl mx-auto px-4 py-3.5 space-y-3">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <!-- 산업 필터 -->
        <div id="industry-filters" class="flex flex-wrap items-center gap-1.5"></div>

        <!-- 관련도 / 일정 필터 & 검색 -->
        <div class="flex flex-wrap items-center gap-2">
          <label class="inline-flex items-center gap-2 text-xs font-semibold text-slate-700 cursor-pointer select-none bg-slate-100 hover:bg-slate-200/70 px-3 py-1.5 rounded-lg transition">
            <input id="relevance-toggle" type="checkbox" onchange="onFilterControlChange()" class="w-4 h-4 accent-emerald-600 rounded" />
            <span id="relevance-label">HIGH / MEDIUM만 보기</span>
          </label>
          <label class="inline-flex items-center gap-2 text-xs font-semibold text-slate-700 cursor-pointer select-none bg-slate-100 hover:bg-slate-200/70 px-3 py-1.5 rounded-lg transition">
            <input id="deadline-toggle" type="checkbox" onchange="onFilterControlChange()" class="w-4 h-4 accent-rose-600 rounded" />
            <span id="deadline-label">일정 있는 문서만</span>
          </label>
          <input id="search-box" type="text" oninput="onFilterControlChange()" placeholder="키워드 검색 (OSHA, EPA, PFAS...)"
            class="text-xs px-3 py-1.5 rounded-lg border border-slate-300 focus:outline-none focus:ring-2 focus:ring-emerald-500 w-48 sm:w-52" />
        </div>
      </div>

      <!-- 기관별 필터 + 초기화 버튼 -->
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div id="agency-filters" class="flex flex-wrap items-center gap-1.5"></div>
        <button id="reset-filters-btn" onclick="resetAllFilters()"
          class="hidden text-xs font-semibold text-slate-600 hover:text-slate-900 px-2.5 py-1 rounded-lg bg-slate-100 hover:bg-slate-200 transition">
          ↺ 필터 초기화
        </button>
      </div>

      <!-- 요약 통계 바 -->
      <div class="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500 pt-1 border-t border-slate-100">
        <div id="stats-text"></div>
        <div id="source-note" class="text-[11px] text-slate-400"></div>
      </div>
    </div>
  </section>

  <!-- 메인 카드 리스트 -->
  <main class="flex-1 max-w-6xl w-full mx-auto px-4 py-6">
    <div id="cards-container" class="grid grid-cols-1 gap-4"></div>
  </main>

  <!-- 최하단 고정 면책 문구 -->
  <footer class="bg-slate-900 text-slate-300 border-t border-slate-800 mt-10">
    <div class="max-w-6xl mx-auto px-4 py-4 text-xs leading-relaxed flex flex-col sm:flex-row sm:items-center justify-between gap-2">
      <p id="footer-disclaimer"></p>
      <span class="text-[11px] text-slate-500 shrink-0">Source: federalregister.gov API</span>
    </div>
  </footer>

  <script>
    const DOCS = __DOCS_JSON__;
    const SOURCE_DISCLAIMER = __DISCLAIMER_JSON__;
    const GENERATED_AT = "__GENERATED_AT__";

    let currentLang = "ko";
    let currentIndustry = "ALL";
    let currentAgency = "ALL";
    let dashboardOpen = true;

    const INDUSTRY_META = {
      ALL: { ko: "전체", en: "All Industries" },
      semiconductor: { ko: "반도체·장비", en: "Semiconductor & Equip" },
      robotics_machinery: { ko: "로봇·기계", en: "Robotics & Machinery" },
      power_electrical: { ko: "전력·전기", en: "Power & Electrical" },
      auto_ev_parts: { ko: "자동차부품", en: "Auto & EV Parts" }
    };

    const UI_TEXT = {
      ko: {
        headerTitle: "미국 규제 레이더 브리핑",
        headerSub: "OSHA · BIS · EPA · DOE 공식 연방관보 기반 | 생성 시각: " + GENERATED_AT,
        dashboardHide: "대시보드 접기",
        dashboardShow: "대시보드 펼치기",
        kpiTotalLabel: "전체 핵심 규제",
        kpiTotalSub: (r, p) => `확정 Rule ${r}건 · 입법예고 ${p}건`,
        kpiHighMedLabel: "HIGH · MEDIUM 핵심",
        kpiHighMedSub: (h, m) => `HIGH ${h}건 · MEDIUM ${m}건 (클릭해 필터)`,
        kpiDeadlinesLabel: "시행 · 마감 일정",
        kpiDeadlinesSub: (u) => `예정/진행 일정 ${u}건 (클릭해 필터)`,
        kpiAgenciesLabel: "모니터링 연방기관",
        kpiAgenciesSub: "매일 자동 수집 (RULE / PRORULE)",
        chartAgencyTitle: "기관별 규제 현황",
        chartAgencyHint: "기관 행을 클릭하면 해당 기관 문서만 필터링됩니다.",
        chartIndustryTitle: "산업군별 영향 분포",
        chartIndustryBadge: "중복 태깅 포함",
        chartIndustryHint: "산업군을 클릭하면 아래 브리핑 카드가 즉시 필터링됩니다.",
        timelineTitle: "주요 시행 · 의견마감 일정",
        timelineEmpty: "현재 등록된 시행일·의견마감 일정이 없습니다.",
        timelineHint: "일정을 클릭하면 해당 규제 요약 카드로 바로 이동합니다.",
        timelineCount: (n) => `${n}건`,
        allAgencies: "전체 기관",
        relevanceLabel: "HIGH / MEDIUM만 보기",
        deadlineLabel: "일정 있는 문서만",
        resetFilters: "↺ 필터 초기화",
        searchPlaceholder: "키워드 검색 (OSHA, EPA, 에너지...)",
        pubDate: "발표일",
        effectiveDate: "시행일",
        commentDue: "의견마감",
        sourceBtn: "미국 연방관보 공식 원문 보기 ↗",
        noSummary: "요약 정보가 없습니다. 아래 공식 원문을 확인해 주세요.",
        emptyState: "선택한 필터 조건에 맞는 규제 문서가 없습니다. 필터를 초기화하거나 조건을 완화해 보세요.",
        untagged: "일반/기타",
        dDayPast: "시행/경과",
        dDayToday: "D-Day",
        unitCount: "건",
        disclaimer: "※ 공개된 미국 연방관보(Federal Register) 기반 모니터링 요약이며 법률·인증 자문이 아닙니다. 중요한 의사결정 전 반드시 공식 원문을 확인하세요."
      },
      en: {
        headerTitle: "U.S. Regulatory Radar Briefing",
        headerSub: "Official U.S. Federal Register (OSHA · BIS · EPA · DOE) | Generated: " + GENERATED_AT,
        dashboardHide: "Hide Dashboard",
        dashboardShow: "Show Dashboard",
        kpiTotalLabel: "Tracked Rules",
        kpiTotalSub: (r, p) => `Final Rule ${r} · Proposed ${p}`,
        kpiHighMedLabel: "HIGH / MEDIUM Impact",
        kpiHighMedSub: (h, m) => `HIGH ${h} · MEDIUM ${m} (Click to filter)`,
        kpiDeadlinesLabel: "Dated Deadlines",
        kpiDeadlinesSub: (u) => `${u} upcoming/active dates (Click to filter)`,
        kpiAgenciesLabel: "Active Agencies",
        kpiAgenciesSub: "Automated daily scan (RULE / PRORULE)",
        chartAgencyTitle: "Breakdown by Agency",
        chartAgencyHint: "Click an agency row to filter documents below.",
        chartIndustryTitle: "Industry Impact Distribution",
        chartIndustryBadge: "Multi-tag enabled",
        chartIndustryHint: "Click an industry row to filter briefing cards.",
        timelineTitle: "Key Effective & Comment Dates",
        timelineEmpty: "No effective dates or comment deadlines listed.",
        timelineHint: "Click any date to jump directly to its briefing card.",
        timelineCount: (n) => `${n} dates`,
        allAgencies: "All Agencies",
        relevanceLabel: "HIGH / MEDIUM Only",
        deadlineLabel: "With Deadlines Only",
        resetFilters: "↺ Reset Filters",
        searchPlaceholder: "Search keywords (OSHA, EPA, energy...)",
        pubDate: "Published",
        effectiveDate: "Effective",
        commentDue: "Comments Close",
        sourceBtn: "View Official Federal Register Source ↗",
        noSummary: "No summary available. Please check the official source link below.",
        emptyState: "No regulatory documents match the current filters. Try resetting filters or broadening your search.",
        untagged: "General / Other",
        dDayPast: "Elapsed",
        dDayToday: "D-Day",
        unitCount: "",
        disclaimer: "※ Informational monitoring summary based on public U.S. Federal Register data. Not legal or certification advice. Always verify against the official source."
      }
    };

    function escapeHtml(str) {
      return String(str || "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
    }

    function parseLocalDate(dateStr) {
      if (!dateStr) return null;
      const parts = String(dateStr).split("-");
      if (parts.length !== 3) return null;
      const y = Number(parts[0]), m = Number(parts[1]), d = Number(parts[2]);
      if (!y || !m || !d) return null;
      return new Date(y, m - 1, d);
    }

    function getDayDiffFromToday(dateStr) {
      const target = parseLocalDate(dateStr);
      if (!target) return null;
      const now = new Date();
      const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
      return Math.round((target - today) / (1000 * 60 * 60 * 24));
    }

    function formatDDayBadge(diff) {
      const t = UI_TEXT[currentLang];
      if (diff === null) return { text: "", cls: "bg-slate-100 text-slate-600" };
      if (diff < 0) return { text: t.dDayPast, cls: "bg-slate-100 text-slate-500" };
      if (diff === 0) return { text: t.dDayToday, cls: "bg-rose-600 text-white" };
      if (diff <= 14) return { text: `D-${diff}`, cls: "bg-rose-100 text-rose-700 border border-rose-200" };
      if (diff <= 45) return { text: `D-${diff}`, cls: "bg-amber-100 text-amber-800 border border-amber-200" };
      return { text: `D-${diff}`, cls: "bg-blue-50 text-blue-700 border border-blue-200" };
    }

    function agencyColorClass(code) {
      const map = {
        OSHA: "bg-orange-100 text-orange-800 border-orange-200",
        BIS: "bg-indigo-100 text-indigo-800 border-indigo-200",
        EPA: "bg-emerald-100 text-emerald-800 border-emerald-200",
        DOE: "bg-sky-100 text-sky-800 border-sky-200",
        FERC: "bg-cyan-100 text-cyan-800 border-cyan-200"
      };
      return map[code] || "bg-slate-100 text-slate-700 border-slate-200";
    }

    function relevanceBadgeClass(rel) {
      if (rel === "HIGH") return "bg-rose-100 text-rose-700 border-rose-200";
      if (rel === "MEDIUM") return "bg-amber-100 text-amber-800 border-amber-200";
      return "bg-slate-100 text-slate-500 border-slate-200";
    }

    function docTypeBadgeClass(docType) {
      const t = String(docType || "").toLowerCase();
      if (t.includes("proposed") || t === "prorule") {
        return "bg-amber-50 text-amber-800 border border-amber-200";
      }
      if (t === "rule") {
        return "bg-blue-50 text-blue-800 border border-blue-200";
      }
      return "bg-slate-100 text-slate-600";
    }

    function toggleDashboard() {
      dashboardOpen = !dashboardOpen;
      document.getElementById("dashboard-section").classList.toggle("hidden", !dashboardOpen);
      updateDashboardToggleLabel();
    }

    function updateDashboardToggleLabel() {
      const t = UI_TEXT[currentLang];
      document.getElementById("dashboard-toggle-label").textContent = dashboardOpen ? t.dashboardHide : t.dashboardShow;
    }

    function setLang(lang) {
      currentLang = lang;
      const koBtn = document.getElementById("lang-ko");
      const enBtn = document.getElementById("lang-en");

      if (lang === "ko") {
        koBtn.className = "px-3 py-1.5 rounded-lg bg-emerald-500 text-slate-950 transition";
        enBtn.className = "px-3 py-1.5 rounded-lg text-slate-300 hover:text-white transition";
      } else {
        enBtn.className = "px-3 py-1.5 rounded-lg bg-emerald-500 text-slate-950 transition";
        koBtn.className = "px-3 py-1.5 rounded-lg text-slate-300 hover:text-white transition";
      }
      renderAll();
    }

    function setIndustry(ind) {
      currentIndustry = (currentIndustry === ind && ind !== "ALL") ? "ALL" : ind;
      renderAll();
    }

    function setAgency(ag) {
      currentAgency = (currentAgency === ag && ag !== "ALL") ? "ALL" : ag;
      renderAll();
    }

    function toggleKpiHighMed() {
      const cb = document.getElementById("relevance-toggle");
      cb.checked = !cb.checked;
      renderAll();
    }

    function toggleKpiDeadlines() {
      const cb = document.getElementById("deadline-toggle");
      cb.checked = !cb.checked;
      renderAll();
    }

    function resetAllFilters() {
      currentIndustry = "ALL";
      currentAgency = "ALL";
      document.getElementById("relevance-toggle").checked = false;
      document.getElementById("deadline-toggle").checked = false;
      document.getElementById("search-box").value = "";
      renderAll();
    }

    function onFilterControlChange() {
      renderDashboard();
      renderResetButton();
      renderCards();
    }

    function jumpToDoc(docId) {
      // 필터에 의해 해당 카드가 숨겨져 있다면 필터를 먼저 해제
      let card = document.getElementById(`doc-card-${docId}`);
      if (!card) {
        resetAllFilters();
        card = document.getElementById(`doc-card-${docId}`);
      }
      if (card) {
        card.scrollIntoView({ behavior: "smooth", block: "center" });
        card.classList.remove("card-highlight");
        void card.offsetWidth;
        card.classList.add("card-highlight");
      }
    }

    function renderResetButton() {
      const t = UI_TEXT[currentLang];
      const hasActive =
        currentIndustry !== "ALL" ||
        currentAgency !== "ALL" ||
        document.getElementById("relevance-toggle").checked ||
        document.getElementById("deadline-toggle").checked ||
        (document.getElementById("search-box").value || "").trim().length > 0;

      const btn = document.getElementById("reset-filters-btn");
      btn.textContent = t.resetFilters;
      btn.classList.toggle("hidden", !hasActive);
    }

    function renderDashboard() {
      const t = UI_TEXT[currentLang];
      const total = DOCS.length;
      const ruleCount = DOCS.filter(d => String(d.type || "").toLowerCase() === "rule").length;
      const proposedCount = DOCS.filter(d => {
        const s = String(d.type || "").toLowerCase();
        return s.includes("proposed") || s === "prorule";
      }).length;

      const highCount = DOCS.filter(d => d.relevance === "HIGH").length;
      const medCount = DOCS.filter(d => d.relevance === "MEDIUM").length;
      const highMedCount = highCount + medCount;

      const datedDocs = DOCS.filter(d => d.comments_close_on || d.effective_on);
      const upcomingCount = datedDocs.filter(d => {
        const cDiff = getDayDiffFromToday(d.comments_close_on);
        const eDiff = getDayDiffFromToday(d.effective_on);
        return (cDiff !== null && cDiff >= 0) || (eDiff !== null && eDiff >= 0);
      }).length;

      const activeAgencies = ["OSHA", "BIS", "EPA", "DOE"].filter(code =>
        DOCS.some(d => (d.agencies || []).some(a => a.code === code))
      );

      const relChecked = document.getElementById("relevance-toggle").checked;
      const dlChecked = document.getElementById("deadline-toggle").checked;

      // 1. KPI 카드 4개 렌더링
      document.getElementById("kpi-grid").innerHTML = `
        <button onclick="resetAllFilters()"
          class="text-left bg-white rounded-2xl border border-slate-200 p-4 shadow-sm hover:border-slate-400 transition">
          <div class="flex items-center justify-between">
            <span class="text-[11px] font-semibold text-slate-500">${escapeHtml(t.kpiTotalLabel)}</span>
            <span class="text-sm">📑</span>
          </div>
          <div class="mt-2 flex items-baseline gap-1">
            <span class="text-2xl sm:text-3xl font-black text-slate-900">${total}</span>
            <span class="text-xs font-semibold text-slate-400">${escapeHtml(t.unitCount)}</span>
          </div>
          <div class="mt-1.5 text-[11px] text-slate-500">${escapeHtml(t.kpiTotalSub(ruleCount, proposedCount))}</div>
        </button>

        <button onclick="toggleKpiHighMed()"
          class="text-left bg-white rounded-2xl border p-4 shadow-sm transition ${relChecked ? 'border-emerald-500 ring-2 ring-emerald-500/20 bg-emerald-50/30' : 'border-slate-200 hover:border-emerald-400'}">
          <div class="flex items-center justify-between">
            <span class="text-[11px] font-semibold text-slate-500">${escapeHtml(t.kpiHighMedLabel)}</span>
            <span class="text-sm">🎯</span>
          </div>
          <div class="mt-2 flex items-baseline gap-1.5">
            <span class="text-2xl sm:text-3xl font-black text-emerald-600">${highMedCount}</span>
            <span class="text-xs font-semibold text-slate-400">${total ? Math.round((highMedCount / total) * 100) : 0}%</span>
          </div>
          <div class="mt-1.5 text-[11px] text-slate-500">${escapeHtml(t.kpiHighMedSub(highCount, medCount))}</div>
        </button>

        <button onclick="toggleKpiDeadlines()"
          class="text-left bg-white rounded-2xl border p-4 shadow-sm transition ${dlChecked ? 'border-rose-500 ring-2 ring-rose-500/20 bg-rose-50/30' : 'border-slate-200 hover:border-rose-400'}">
          <div class="flex items-center justify-between">
            <span class="text-[11px] font-semibold text-slate-500">${escapeHtml(t.kpiDeadlinesLabel)}</span>
            <span class="text-sm">⏰</span>
          </div>
          <div class="mt-2 flex items-baseline gap-1">
            <span class="text-2xl sm:text-3xl font-black text-rose-600">${datedDocs.length}</span>
            <span class="text-xs font-semibold text-slate-400">${escapeHtml(t.unitCount)}</span>
          </div>
          <div class="mt-1.5 text-[11px] text-slate-500">${escapeHtml(t.kpiDeadlinesSub(upcomingCount))}</div>
        </button>

        <div class="bg-white rounded-2xl border border-slate-200 p-4 shadow-sm">
          <div class="flex items-center justify-between">
            <span class="text-[11px] font-semibold text-slate-500">${escapeHtml(t.kpiAgenciesLabel)}</span>
            <span class="text-sm">🏛️</span>
          </div>
          <div class="mt-2 flex items-center gap-1 flex-wrap">
            ${(activeAgencies.length ? activeAgencies : ["OSHA", "BIS", "EPA", "DOE"]).map(code =>
              `<span class="text-[10px] font-bold px-1.5 py-0.5 rounded border ${agencyColorClass(code)}">${code}</span>`
            ).join("")}
          </div>
          <div class="mt-2 text-[11px] text-slate-500">${escapeHtml(t.kpiAgenciesSub)}</div>
        </div>
      `;

      // 2. 기관별 · 유형별 가로 막대 차트
      const agencyKeys = ["OSHA", "BIS", "EPA", "DOE"];
      const maxAgencyCount = Math.max(1, ...agencyKeys.map(k =>
        DOCS.filter(d => (d.agencies || []).some(a => a.code === k)).length
      ));

      document.getElementById("agency-chart").innerHTML = agencyKeys.map(code => {
        const list = DOCS.filter(d => (d.agencies || []).some(a => a.code === code));
        const rCount = list.filter(d => String(d.type || "").toLowerCase() === "rule").length;
        const pCount = list.length - rCount;
        const rPct = Math.round((rCount / maxAgencyCount) * 100);
        const pPct = Math.round((pCount / maxAgencyCount) * 100);
        const isActive = currentAgency === code;

        return `
          <button onclick="setAgency('${code}')"
            class="w-full text-left p-2 rounded-xl transition ${isActive ? 'bg-emerald-50 ring-1 ring-emerald-400' : 'hover:bg-slate-50'}">
            <div class="flex items-center justify-between text-xs mb-1">
              <span class="font-bold text-slate-800 flex items-center gap-1.5">
                <span class="text-[10px] px-1.5 py-0.5 rounded border ${agencyColorClass(code)}">${code}</span>
              </span>
              <span class="text-[11px] font-semibold text-slate-600">
                ${list.length}${escapeHtml(t.unitCount)}
                <span class="text-[10px] text-slate-400 font-normal">(${rCount}R / ${pCount}P)</span>
              </span>
            </div>
            <div class="w-full h-2 bg-slate-100 rounded-full overflow-hidden flex">
              <div class="bg-blue-500 h-full transition-all" style="width:${rPct}%"></div>
              <div class="bg-amber-400 h-full transition-all" style="width:${pPct}%"></div>
            </div>
          </button>
        `;
      }).join("");

      // 3. 산업군별 분포 가로 막대 차트
      const indKeys = ["semiconductor", "robotics_machinery", "power_electrical", "auto_ev_parts"];
      const indCounts = indKeys.map(k => ({
        key: k,
        label: INDUSTRY_META[k][currentLang],
        count: DOCS.filter(d => (d.industry_tags || []).includes(k)).length
      }));
      const untaggedCount = DOCS.filter(d => !d.industry_tags || d.industry_tags.length === 0).length;
      const maxIndCount = Math.max(1, untaggedCount, ...indCounts.map(x => x.count));

      const indRowsHtml = indCounts.map(item => {
        const pct = Math.round((item.count / maxIndCount) * 100);
        const isActive = currentIndustry === item.key;
        return `
          <button onclick="setIndustry('${item.key}')"
            class="w-full text-left p-1.5 rounded-xl transition ${isActive ? 'bg-slate-900 text-white' : 'hover:bg-slate-50 text-slate-700'}">
            <div class="flex items-center justify-between text-xs mb-1">
              <span class="font-semibold">${escapeHtml(item.label)}</span>
              <span class="font-bold ${isActive ? 'text-emerald-300' : 'text-slate-900'}">${item.count}${escapeHtml(t.unitCount)}</span>
            </div>
            <div class="w-full h-2 ${isActive ? 'bg-slate-700' : 'bg-slate-100'} rounded-full overflow-hidden">
              <div class="bg-emerald-500 h-full rounded-full transition-all" style="width:${pct}%"></div>
            </div>
          </button>
        `;
      }).join("");

      const untaggedPct = Math.round((untaggedCount / maxIndCount) * 100);
      document.getElementById("industry-chart").innerHTML = indRowsHtml + `
        <div class="p-1.5">
          <div class="flex items-center justify-between text-xs mb-1 text-slate-500">
            <span>${escapeHtml(t.untagged)}</span>
            <span class="font-semibold">${untaggedCount}${escapeHtml(t.unitCount)}</span>
          </div>
          <div class="w-full h-1.5 bg-slate-100 rounded-full overflow-hidden">
            <div class="bg-slate-300 h-full rounded-full transition-all" style="width:${untaggedPct}%"></div>
          </div>
        </div>
      `;

      // 4. 주요 시행 · 의견마감 타임라인
      const events = [];
      DOCS.forEach(doc => {
        const primaryAgency = (doc.agencies && doc.agencies[0]) ? doc.agencies[0].code : "US";
        const title = currentLang === "ko" ? doc.title_ko : doc.title_en;
        if (doc.comments_close_on) {
          events.push({
            docId: doc.id,
            date: doc.comments_close_on,
            diff: getDayDiffFromToday(doc.comments_close_on),
            kind: "comment",
            kindLabel: t.commentDue,
            agency: primaryAgency,
            title
          });
        }
        if (doc.effective_on) {
          events.push({
            docId: doc.id,
            date: doc.effective_on,
            diff: getDayDiffFromToday(doc.effective_on),
            kind: "effective",
            kindLabel: t.effectiveDate,
            agency: primaryAgency,
            title
          });
        }
      });

      // 다가오는 일정(diff >= 0) 우선 가까운 순, 그다음 최근 경과 순
      events.sort((a, b) => {
        const aFuture = (a.diff !== null && a.diff >= 0) ? 0 : 1;
        const bFuture = (b.diff !== null && b.diff >= 0) ? 0 : 1;
        if (aFuture !== bFuture) return aFuture - bFuture;
        if (aFuture === 0) return (a.diff ?? 9999) - (b.diff ?? 9999);
        return (b.diff ?? -9999) - (a.diff ?? -9999);
      });

      document.getElementById("timeline-count-badge").textContent = t.timelineCount(events.length);
      const timelineEl = document.getElementById("deadline-timeline");
      if (events.length === 0) {
        timelineEl.innerHTML = `<div class="text-xs text-slate-400 py-6 text-center">${escapeHtml(t.timelineEmpty)}</div>`;
      } else {
        timelineEl.innerHTML = events.slice(0, 5).map(ev => {
          const dBadge = formatDDayBadge(ev.diff);
          const kindColor = ev.kind === "comment" ? "text-rose-700" : "text-blue-700";
          return `
            <button onclick="jumpToDoc(${ev.docId})"
              class="w-full text-left p-2 rounded-xl border border-slate-100 hover:border-emerald-300 hover:bg-emerald-50/40 transition flex items-start justify-between gap-2">
              <div class="min-w-0">
                <div class="flex items-center gap-1.5 text-[10px] mb-0.5">
                  <span class="font-bold px-1.5 py-0.5 rounded border ${agencyColorClass(ev.agency)}">${escapeHtml(ev.agency)}</span>
                  <span class="font-semibold ${kindColor}">${escapeHtml(ev.kindLabel)} · ${escapeHtml(ev.date)}</span>
                </div>
                <div class="text-xs font-medium text-slate-800 truncate">${escapeHtml(ev.title)}</div>
              </div>
              <span class="shrink-0 text-[10px] font-bold px-2 py-0.5 rounded-full ${dBadge.cls}">
                ${escapeHtml(dBadge.text)}
              </span>
            </button>
          `;
        }).join("");
      }
    }

    function renderAgencyFilters() {
      const t = UI_TEXT[currentLang];
      const container = document.getElementById("agency-filters");
      const keys = ["ALL", "OSHA", "BIS", "EPA", "DOE"];

      container.innerHTML = keys.map(key => {
        const count = key === "ALL"
          ? DOCS.length
          : DOCS.filter(d => (d.agencies || []).some(a => a.code === key)).length;
        const active = currentAgency === key;
        const label = key === "ALL" ? t.allAgencies : key;
        const cls = active
          ? "bg-emerald-600 text-white border-emerald-600"
          : "bg-slate-50 text-slate-600 border-slate-200 hover:bg-slate-100";

        return `
          <button onclick="setAgency('${key}')"
            class="px-2.5 py-1 rounded-lg text-[11px] font-bold border transition flex items-center gap-1.5 ${cls}">
            <span>${escapeHtml(label)}</span>
            <span class="text-[10px] px-1.5 py-0.5 rounded-full ${active ? 'bg-white/20 text-white' : 'bg-white text-slate-500'}">${count}</span>
          </button>
        `;
      }).join("");
    }

    function renderIndustryFilters() {
      const container = document.getElementById("industry-filters");
      const keys = ["ALL", "semiconductor", "robotics_machinery", "power_electrical", "auto_ev_parts"];

      container.innerHTML = keys.map(key => {
        const count = key === "ALL"
          ? DOCS.length
          : DOCS.filter(d => (d.industry_tags || []).includes(key)).length;
        const active = currentIndustry === key;
        const label = INDUSTRY_META[key][currentLang];
        const cls = active
          ? "bg-slate-900 text-white border-slate-900"
          : "bg-white text-slate-600 border-slate-200 hover:bg-slate-50";

        return `
          <button onclick="setIndustry('${key}')"
            class="px-3 py-1.5 rounded-full text-xs font-semibold border transition flex items-center gap-1.5 ${cls}">
            <span>${escapeHtml(label)}</span>
            <span class="text-[10px] px-1.5 py-0.5 rounded-full ${active ? 'bg-white/20 text-white' : 'bg-slate-100 text-slate-500'}">${count}</span>
          </button>
        `;
      }).join("");
    }

    function renderCards() {
      const t = UI_TEXT[currentLang];
      const onlyImportant = document.getElementById("relevance-toggle").checked;
      const onlyDeadlines = document.getElementById("deadline-toggle").checked;
      const query = (document.getElementById("search-box").value || "").trim().toLowerCase();

      const filtered = DOCS.filter(doc => {
        const indOk = currentIndustry === "ALL" || (doc.industry_tags || []).includes(currentIndustry);
        const agOk = currentAgency === "ALL" || (doc.agencies || []).some(a => a.code === currentAgency);
        const relOk = !onlyImportant || doc.relevance === "HIGH" || doc.relevance === "MEDIUM";
        const dlOk = !onlyDeadlines || Boolean(doc.comments_close_on || doc.effective_on);
        const hay = [
          doc.title_ko,
          doc.title_en,
          ...(doc.summary_ko || []),
          ...(doc.summary_en || []),
          ...(doc.agencies || []).map(a => a.code + " " + a.full),
          ...(doc.industry_tags || [])
        ].join(" ").toLowerCase();
        const queryOk = !query || hay.includes(query);
        return indOk && agOk && relOk && dlOk && queryOk;
      });

      const highMedCount = DOCS.filter(d => d.relevance === "HIGH" || d.relevance === "MEDIUM").length;
      document.getElementById("stats-text").innerHTML = currentLang === "ko"
        ? `표시 중 <strong class="text-slate-900">${filtered.length}건</strong> / 전체 ${DOCS.length}건 (HIGH·MEDIUM: <strong class="text-emerald-700">${highMedCount}건</strong>)`
        : `Showing <strong class="text-slate-900">${filtered.length}</strong> of ${DOCS.length} documents (HIGH/MEDIUM: <strong class="text-emerald-700">${highMedCount}</strong>)`;

      const container = document.getElementById("cards-container");
      if (filtered.length === 0) {
        container.innerHTML = `
          <div class="bg-white rounded-2xl border border-slate-200 p-10 text-center text-sm text-slate-500">
            ${escapeHtml(t.emptyState)}
          </div>
        `;
        return;
      }

      container.innerHTML = filtered.map(doc => {
        const title = currentLang === "ko" ? doc.title_ko : doc.title_en;
        const subtitle = currentLang === "ko" && doc.title_en && doc.title_en !== doc.title_ko
          ? `<div class="text-xs text-slate-400 mt-1">${escapeHtml(doc.title_en)}</div>`
          : "";
        const lines = currentLang === "ko" ? doc.summary_ko : doc.summary_en;

        const agencyBadges = (doc.agencies || []).map(a =>
          `<span title="${escapeHtml(a.full)}" class="text-[11px] font-bold px-2.5 py-0.5 rounded-md border ${agencyColorClass(a.code)}">${escapeHtml(a.code)}</span>`
        ).join("");

        const tagBadges = (doc.industry_tags && doc.industry_tags.length > 0)
          ? doc.industry_tags.map(tag => {
              const label = INDUSTRY_META[tag] ? INDUSTRY_META[tag][currentLang] : tag;
              return `<span class="text-[11px] font-medium px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200"># ${escapeHtml(label)}</span>`;
            }).join("")
          : `<span class="text-[11px] font-medium px-2 py-0.5 rounded-full bg-slate-100 text-slate-500">${escapeHtml(t.untagged)}</span>`;

        const dateBadges = [
          doc.publication_date
            ? `<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-slate-100 text-slate-600">📅 ${t.pubDate}: <strong>${escapeHtml(doc.publication_date)}</strong></span>`
            : "",
          doc.effective_on
            ? `<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-blue-50 text-blue-700 border border-blue-200">⚡ ${t.effectiveDate}: <strong>${escapeHtml(doc.effective_on)}</strong></span>`
            : "",
          doc.comments_close_on
            ? `<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-rose-50 text-rose-700 border border-rose-200">⏰ ${t.commentDue}: <strong>${escapeHtml(doc.comments_close_on)}</strong></span>`
            : ""
        ].filter(Boolean).join("");

        const summaryHtml = (lines && lines.length > 0)
          ? `<ul class="space-y-1.5 text-sm text-slate-700 leading-relaxed">
              ${lines.map(l => `<li class="flex gap-2"><span class="text-emerald-600 font-bold">•</span><span>${escapeHtml(l)}</span></li>`).join("")}
             </ul>`
          : `<p class="text-sm text-slate-400 italic">${escapeHtml(t.noSummary)}</p>`;

        return `
          <article id="doc-card-${doc.id}" class="bg-white rounded-2xl border border-slate-200 p-5 shadow-sm hover:shadow-md transition space-y-3.5">
            <!-- 상단 배지 줄 -->
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex flex-wrap items-center gap-1.5">
                ${agencyBadges}
                <span class="text-[11px] font-semibold px-2 py-0.5 rounded ${docTypeBadgeClass(doc.type)}">${escapeHtml(doc.type)}</span>
                <span class="text-[11px] font-bold px-2 py-0.5 rounded border ${relevanceBadgeClass(doc.relevance)}">
                  ${escapeHtml(doc.relevance)}
                </span>
              </div>
              <div class="flex flex-wrap items-center gap-1.5">
                ${tagBadges}
              </div>
            </div>

            <!-- 제목 -->
            <div>
              <h2 class="text-base sm:text-lg font-bold text-slate-900 leading-snug">
                ${escapeHtml(title)}
              </h2>
              ${subtitle}
            </div>

            <!-- 날짜 배지 -->
            <div class="flex flex-wrap items-center gap-2 text-[11px]">
              ${dateBadges}
            </div>

            <!-- 핵심 요약 -->
            <div class="p-4 rounded-xl bg-slate-50 border border-slate-200/80">
              ${summaryHtml}
            </div>

            <!-- 하단 원문 링크 -->
            <div class="flex flex-wrap items-center justify-between gap-2 pt-1">
              <span class="text-[11px] text-slate-400">
                ${escapeHtml((doc.agencies || []).map(a => a.full).join(" · "))}
              </span>
              <a href="${escapeHtml(doc.html_url)}" target="_blank" rel="noopener noreferrer"
                class="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg bg-slate-900 hover:bg-slate-800 text-white text-xs font-semibold transition">
                ${escapeHtml(t.sourceBtn)}
              </a>
            </div>
          </article>
        `;
      }).join("");
    }

    function renderAll() {
      const t = UI_TEXT[currentLang];
      document.getElementById("header-title").textContent = t.headerTitle;
      document.getElementById("header-sub").textContent = t.headerSub;
      document.getElementById("chart-agency-title").textContent = t.chartAgencyTitle;
      document.getElementById("chart-agency-hint").textContent = t.chartAgencyHint;
      document.getElementById("chart-industry-title").textContent = t.chartIndustryTitle;
      document.getElementById("chart-industry-badge").textContent = t.chartIndustryBadge;
      document.getElementById("chart-industry-hint").textContent = t.chartIndustryHint;
      document.getElementById("timeline-title").textContent = t.timelineTitle;
      document.getElementById("timeline-hint").textContent = t.timelineHint;
      document.getElementById("relevance-label").textContent = t.relevanceLabel;
      document.getElementById("deadline-label").textContent = t.deadlineLabel;
      document.getElementById("search-box").placeholder = t.searchPlaceholder;
      document.getElementById("footer-disclaimer").textContent = t.disclaimer;
      document.getElementById("source-note").textContent = SOURCE_DISCLAIMER || "";
      updateDashboardToggleLabel();
      renderDashboard();
      renderIndustryFilters();
      renderAgencyFilters();
      renderResetButton();
      renderCards();
    }

    renderAll();
  </script>
</body>
</html>
"""

    return (
        template
        .replace("__GENERATED_AT__", generated_at)
        .replace("__DOCS_JSON__", safe_json)
        .replace("__DISCLAIMER_JSON__", safe_disclaimer)
    )


  <!-- 상단 헤더 -->
  <header class="bg-slate-950 text-white border-b border-slate-800 sticky top-0 z-30">
    <div class="max-w-6xl mx-auto px-4 py-4 flex flex-wrap items-center justify-between gap-3">
      <div class="flex items-center gap-3">
        <div class="w-9 h-9 rounded-xl bg-emerald-500 text-slate-950 font-black flex items-center justify-center text-sm shadow">
          US
        </div>
        <div>
          <div class="flex items-center gap-2 flex-wrap">
            <h1 id="header-title" class="text-base sm:text-lg font-bold tracking-tight">
              미국 규제 레이더 브리핑
            </h1>
            <span class="text-[11px] px-2 py-0.5 rounded-full bg-emerald-500/20 text-emerald-300 border border-emerald-500/30 font-semibold">
              Federal Register Live
            </span>
          </div>
          <p id="header-sub" class="text-xs text-slate-400">
            OSHA · BIS · EPA · DOE 공식 연방관보 기반 | 생성 시각: {generated_at}
          </p>
        </div>
      </div>

      <!-- 언어 전환 버튼 -->
      <div class="flex items-center gap-1 bg-slate-900 p-1 rounded-xl border border-slate-800 text-xs font-semibold">
        <button id="lang-ko" onclick="setLang('ko')" class="px-3 py-1.5 rounded-lg bg-emerald-500 text-slate-950 transition">
          한국어 보기
        </button>
        <button id="lang-en" onclick="setLang('en')" class="px-3 py-1.5 rounded-lg text-slate-300 hover:text-white transition">
          English
        </button>
      </div>
    </div>
  </header>

  <!-- 필터 컨트롤 바 -->
  <section class="bg-white border-b border-slate-200 shadow-sm">
    <div class="max-w-6xl mx-auto px-4 py-3.5 space-y-3">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <!-- 산업 필터 -->
        <div id="industry-filters" class="flex flex-wrap items-center gap-1.5"></div>

        <!-- 관련도 필터 & 검색 -->
        <div class="flex flex-wrap items-center gap-3">
          <label class="inline-flex items-center gap-2 text-xs font-semibold text-slate-700 cursor-pointer select-none bg-slate-100 hover:bg-slate-200/70 px-3 py-1.5 rounded-lg transition">
            <input id="relevance-toggle" type="checkbox" onchange="renderCards()" class="w-4 h-4 accent-emerald-600 rounded" />
            <span id="relevance-label">HIGH / MEDIUM만 보기</span>
          </label>
          <input id="search-box" type="text" oninput="renderCards()" placeholder="키워드 검색 (OSHA, EPA, PFAS...)"
            class="text-xs px-3 py-1.5 rounded-lg border border-slate-300 focus:outline-none focus:ring-2 focus:ring-emerald-500 w-52" />
        </div>
      </div>

      <!-- 기관별 필터 -->
      <div id="agency-filters" class="flex flex-wrap items-center gap-1.5"></div>

      <!-- 요약 통계 바 -->
      <div class="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500 pt-1 border-t border-slate-100">
        <div id="stats-text"></div>
        <div id="source-note" class="text-[11px] text-slate-400"></div>
      </div>
    </div>
  </section>

  <!-- 메인 카드 리스트 -->
  <main class="flex-1 max-w-6xl w-full mx-auto px-4 py-6">
    <div id="cards-container" class="grid grid-cols-1 gap-4"></div>
  </main>

  <!-- 최하단 고정 면책 문구 -->
  <footer class="bg-slate-900 text-slate-300 border-t border-slate-800 mt-10">
    <div class="max-w-6xl mx-auto px-4 py-4 text-xs leading-relaxed flex flex-col sm:flex-row sm:items-center justify-between gap-2">
      <p id="footer-disclaimer"></p>
      <span class="text-[11px] text-slate-500 shrink-0">Source: federalregister.gov API</span>
    </div>
  </footer>

  <script>
    const DOCS = {safe_json};
    const SOURCE_DISCLAIMER = {safe_disclaimer};

    let currentLang = "ko";
    let currentIndustry = "ALL";
    let currentAgency = "ALL";

    const INDUSTRY_META = {{
      ALL: {{ ko: "전체", en: "All Industries" }},
      semiconductor: {{ ko: "반도체·장비", en: "Semiconductor & Equip" }},
      robotics_machinery: {{ ko: "로봇·기계", en: "Robotics & Machinery" }},
      power_electrical: {{ ko: "전력·전기", en: "Power & Electrical" }},
      auto_ev_parts: {{ ko: "자동차부품", en: "Auto & EV Parts" }}
    }};

    const UI_TEXT = {{
      ko: {{
        headerTitle: "미국 규제 레이더 브리핑",
        headerSub: "OSHA · BIS · EPA · DOE 공식 연방관보 기반 | 생성 시각: {generated_at}",
        allAgencies: "전체 기관",
        relevanceLabel: "HIGH / MEDIUM만 보기",
        searchPlaceholder: "키워드 검색 (OSHA, EPA, 에너지...)",
        pubDate: "발표일",
        effectiveDate: "시행일",
        commentDue: "의견마감",
        sourceBtn: "미국 연방관보 공식 원문 보기 ↗",
        noSummary: "요약 정보가 없습니다. 아래 공식 원문을 확인해 주세요.",
        emptyState: "선택한 필터 조건에 맞는 규제 문서가 없습니다. 필터를 '전체'로 바꾸거나 체크박스를 해제해 보세요.",
        untagged: "일반/기타",
        disclaimer: "※ 공개된 미국 연방관보(Federal Register) 기반 모니터링 요약이며 법률·인증 자문이 아닙니다. 중요한 의사결정 전 반드시 공식 원문을 확인하세요."
      }},
      en: {{
        headerTitle: "U.S. Regulatory Radar Briefing",
        headerSub: "Official U.S. Federal Register (OSHA · BIS · EPA · DOE) | Generated: {generated_at}",
        allAgencies: "All Agencies",
        relevanceLabel: "HIGH / MEDIUM Only",
        searchPlaceholder: "Search keywords (OSHA, EPA, energy...)",
        pubDate: "Published",
        effectiveDate: "Effective",
        commentDue: "Comments Close",
        sourceBtn: "View Official Federal Register Source ↗",
        noSummary: "No summary available. Please check the official source link below.",
        emptyState: "No regulatory documents match the current filters. Try selecting 'All Industries' or unchecking the relevance filter.",
        untagged: "General / Other",
        disclaimer: "※ Informational monitoring summary based on public U.S. Federal Register data. Not legal or certification advice. Always verify against the official source."
      }}
    }};

    function escapeHtml(str) {{
      return String(str || "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
    }}

    function agencyColorClass(code) {{
      const map = {{
        OSHA: "bg-orange-100 text-orange-800 border-orange-200",
        BIS: "bg-indigo-100 text-indigo-800 border-indigo-200",
        EPA: "bg-emerald-100 text-emerald-800 border-emerald-200",
        DOE: "bg-sky-100 text-sky-800 border-sky-200",
        FERC: "bg-cyan-100 text-cyan-800 border-cyan-200"
      }};
      return map[code] || "bg-slate-100 text-slate-700 border-slate-200";
    }}

    function relevanceBadgeClass(rel) {{
      if (rel === "HIGH") return "bg-rose-100 text-rose-700 border-rose-200";
      if (rel === "MEDIUM") return "bg-amber-100 text-amber-800 border-amber-200";
      return "bg-slate-100 text-slate-500 border-slate-200";
    }}

    function docTypeBadgeClass(docType) {{
      const t = String(docType || "").toLowerCase();
      if (t.includes("proposed") || t === "prorule") {{
        return "bg-amber-50 text-amber-800 border border-amber-200";
      }}
      if (t === "rule") {{
        return "bg-blue-50 text-blue-800 border border-blue-200";
      }}
      return "bg-slate-100 text-slate-600";
    }}

    function setLang(lang) {{
      currentLang = lang;
      const koBtn = document.getElementById("lang-ko");
      const enBtn = document.getElementById("lang-en");

      if (lang === "ko") {{
        koBtn.className = "px-3 py-1.5 rounded-lg bg-emerald-500 text-slate-950 transition";
        enBtn.className = "px-3 py-1.5 rounded-lg text-slate-300 hover:text-white transition";
      }} else {{
        enBtn.className = "px-3 py-1.5 rounded-lg bg-emerald-500 text-slate-950 transition";
        koBtn.className = "px-3 py-1.5 rounded-lg text-slate-300 hover:text-white transition";
      }}
      renderAll();
    }}

    function setIndustry(ind) {{
      currentIndustry = ind;
      renderAll();
    }}

    function setAgency(ag) {{
      currentAgency = ag;
      renderAll();
    }}

    function renderAgencyFilters() {{
      const t = UI_TEXT[currentLang];
      const container = document.getElementById("agency-filters");
      const keys = ["ALL", "OSHA", "BIS", "EPA", "DOE"];

      container.innerHTML = keys.map(key => {{
        const count = key === "ALL"
          ? DOCS.length
          : DOCS.filter(d => (d.agencies || []).some(a => a.code === key)).length;
        const active = currentAgency === key;
        const label = key === "ALL" ? t.allAgencies : key;
        const cls = active
          ? "bg-emerald-600 text-white border-emerald-600"
          : "bg-slate-50 text-slate-600 border-slate-200 hover:bg-slate-100";

        return `
          <button onclick="setAgency('${{key}}')"
            class="px-2.5 py-1 rounded-lg text-[11px] font-bold border transition flex items-center gap-1.5 ${{cls}}">
            <span>${{escapeHtml(label)}}</span>
            <span class="text-[10px] px-1.5 py-0.5 rounded-full ${{active ? 'bg-white/20 text-white' : 'bg-white text-slate-500'}}">${{count}}</span>
          </button>
        `;
      }}).join("");
    }}

    function renderIndustryFilters() {{
      const container = document.getElementById("industry-filters");
      const keys = ["ALL", "semiconductor", "robotics_machinery", "power_electrical", "auto_ev_parts"];

      container.innerHTML = keys.map(key => {{
        const count = key === "ALL"
          ? DOCS.length
          : DOCS.filter(d => (d.industry_tags || []).includes(key)).length;
        const active = currentIndustry === key;
        const label = INDUSTRY_META[key][currentLang];
        const cls = active
          ? "bg-slate-900 text-white border-slate-900"
          : "bg-white text-slate-600 border-slate-200 hover:bg-slate-50";

        return `
          <button onclick="setIndustry('${{key}}')"
            class="px-3 py-1.5 rounded-full text-xs font-semibold border transition flex items-center gap-1.5 ${{cls}}">
            <span>${{escapeHtml(label)}}</span>
            <span class="text-[10px] px-1.5 py-0.5 rounded-full ${{active ? 'bg-white/20 text-white' : 'bg-slate-100 text-slate-500'}}">${{count}}</span>
          </button>
        `;
      }}).join("");
    }}

    function renderCards() {{
      const t = UI_TEXT[currentLang];
      const onlyImportant = document.getElementById("relevance-toggle").checked;
      const query = (document.getElementById("search-box").value || "").trim().toLowerCase();

      const filtered = DOCS.filter(doc => {{
        const indOk = currentIndustry === "ALL" || (doc.industry_tags || []).includes(currentIndustry);
        const agOk = currentAgency === "ALL" || (doc.agencies || []).some(a => a.code === currentAgency);
        const relOk = !onlyImportant || doc.relevance === "HIGH" || doc.relevance === "MEDIUM";
        const hay = [
          doc.title_ko,
          doc.title_en,
          ...(doc.summary_ko || []),
          ...(doc.summary_en || []),
          ...(doc.agencies || []).map(a => a.code + " " + a.full),
          ...(doc.industry_tags || [])
        ].join(" ").toLowerCase();
        const queryOk = !query || hay.includes(query);
        return indOk && agOk && relOk && queryOk;
      }});

      const highMedCount = DOCS.filter(d => d.relevance === "HIGH" || d.relevance === "MEDIUM").length;
      document.getElementById("stats-text").innerHTML = currentLang === "ko"
        ? `표시 중 <strong class="text-slate-900">${{filtered.length}}건</strong> / 전체 ${{DOCS.length}}건 (HIGH·MEDIUM: <strong class="text-emerald-700">${{highMedCount}}건</strong>)`
        : `Showing <strong class="text-slate-900">${{filtered.length}}</strong> of ${{DOCS.length}} documents (HIGH/MEDIUM: <strong class="text-emerald-700">${{highMedCount}}</strong>)`;

      const container = document.getElementById("cards-container");
      if (filtered.length === 0) {{
        container.innerHTML = `
          <div class="bg-white rounded-2xl border border-slate-200 p-10 text-center text-sm text-slate-500">
            ${{escapeHtml(t.emptyState)}}
          </div>
        `;
        return;
      }}

      container.innerHTML = filtered.map(doc => {{
        const title = currentLang === "ko" ? doc.title_ko : doc.title_en;
        const subtitle = currentLang === "ko" && doc.title_en && doc.title_en !== doc.title_ko
          ? `<div class="text-xs text-slate-400 mt-1">${{escapeHtml(doc.title_en)}}</div>`
          : "";
        const lines = currentLang === "ko" ? doc.summary_ko : doc.summary_en;

        const agencyBadges = (doc.agencies || []).map(a =>
          `<span title="${{escapeHtml(a.full)}}" class="text-[11px] font-bold px-2.5 py-0.5 rounded-md border ${{agencyColorClass(a.code)}}">${{escapeHtml(a.code)}}</span>`
        ).join("");

        const tagBadges = (doc.industry_tags && doc.industry_tags.length > 0)
          ? doc.industry_tags.map(tag => {{
              const label = INDUSTRY_META[tag] ? INDUSTRY_META[tag][currentLang] : tag;
              return `<span class="text-[11px] font-medium px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200"># ${{escapeHtml(label)}}</span>`;
            }}).join("")
          : `<span class="text-[11px] font-medium px-2 py-0.5 rounded-full bg-slate-100 text-slate-500">${{escapeHtml(t.untagged)}}</span>`;

        const dateBadges = [
          doc.publication_date
            ? `<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-slate-100 text-slate-600">📅 ${{t.pubDate}}: <strong>${{escapeHtml(doc.publication_date)}}</strong></span>`
            : "",
          doc.effective_on
            ? `<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-blue-50 text-blue-700 border border-blue-200">⚡ ${{t.effectiveDate}}: <strong>${{escapeHtml(doc.effective_on)}}</strong></span>`
            : "",
          doc.comments_close_on
            ? `<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-rose-50 text-rose-700 border border-rose-200">⏰ ${{t.commentDue}}: <strong>${{escapeHtml(doc.comments_close_on)}}</strong></span>`
            : ""
        ].filter(Boolean).join("");

        const summaryHtml = (lines && lines.length > 0)
          ? `<ul class="space-y-1.5 text-sm text-slate-700 leading-relaxed">
              ${{lines.map(l => `<li class="flex gap-2"><span class="text-emerald-600 font-bold">•</span><span>${{escapeHtml(l)}}</span></li>`).join("")}}
             </ul>`
          : `<p class="text-sm text-slate-400 italic">${{escapeHtml(t.noSummary)}}</p>`;

        return `
          <article class="bg-white rounded-2xl border border-slate-200 p-5 shadow-sm hover:shadow-md transition space-y-3.5">
            <!-- 상단 배지 줄 -->
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex flex-wrap items-center gap-1.5">
                ${{agencyBadges}}
                <span class="text-[11px] font-semibold px-2 py-0.5 rounded ${{docTypeBadgeClass(doc.type)}}">${{escapeHtml(doc.type)}}</span>
                <span class="text-[11px] font-bold px-2 py-0.5 rounded border ${{relevanceBadgeClass(doc.relevance)}}">
                  ${{escapeHtml(doc.relevance)}}
                </span>
              </div>
              <div class="flex flex-wrap items-center gap-1.5">
                ${{tagBadges}}
              </div>
            </div>

            <!-- 제목 -->
            <div>
              <h2 class="text-base sm:text-lg font-bold text-slate-900 leading-snug">
                ${{escapeHtml(title)}}
              </h2>
              ${{subtitle}}
            </div>

            <!-- 날짜 배지 -->
            <div class="flex flex-wrap items-center gap-2 text-[11px]">
              ${{dateBadges}}
            </div>

            <!-- 핵심 요약 -->
            <div class="p-4 rounded-xl bg-slate-50 border border-slate-200/80">
              ${{summaryHtml}}
            </div>

            <!-- 하단 원문 링크 -->
            <div class="flex flex-wrap items-center justify-between gap-2 pt-1">
              <span class="text-[11px] text-slate-400">
                ${{escapeHtml((doc.agencies || []).map(a => a.full).join(" · "))}}
              </span>
              <a href="${{escapeHtml(doc.html_url)}}" target="_blank" rel="noopener noreferrer"
                class="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg bg-slate-900 hover:bg-slate-800 text-white text-xs font-semibold transition">
                ${{escapeHtml(t.sourceBtn)}}
              </a>
            </div>
          </article>
        `;
      }}).join("");
    }}

    function renderAll() {{
      const t = UI_TEXT[currentLang];
      document.getElementById("header-title").textContent = t.headerTitle;
      document.getElementById("header-sub").textContent = t.headerSub;
      document.getElementById("relevance-label").textContent = t.relevanceLabel;
      document.getElementById("search-box").placeholder = t.searchPlaceholder;
      document.getElementById("footer-disclaimer").textContent = t.disclaimer;
      document.getElementById("source-note").textContent = SOURCE_DISCLAIMER || "";
      renderIndustryFilters();
      renderAgencyFilters();
      renderCards();
    }}

    renderAll();
  </script>
</body>
</html>
"""


def main():
    docs, disclaimer = load_documents(INPUT_FILE)
    html = build_html(docs, disclaimer)
    OUTPUT_FILE.write_text(html, encoding="utf-8")
    print(f"✅ 완료! 총 {len(docs)}건의 미국 규제 문서로 브리핑 페이지를 생성했습니다.")
    print(f"📄 파일 위치: {OUTPUT_FILE}")
    print("👉 바탕화면의 us-reg-radar 폴더에서 briefing.html을 더블클릭해 열어보세요!")


if __name__ == "__main__":
    main()
