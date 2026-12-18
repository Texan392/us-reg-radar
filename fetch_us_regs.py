# 4개 핵심 기관과 2026년 이후 기관당 최대 수집 건수 (최대 48건)
TARGET_AGENCIES = [
    ("OSHA", "occupational-safety-and-health-administration"),
    ("BIS", "industry-and-security-bureau"),
    ("EPA", "environmental-protection-agency"),
    ("DOE", "energy-department"),
]
SINCE_DATE = "2026-01-01"  # 2026년 신설·개정된 규제부터 수집
ITEMS_PER_AGENCY = 12
CANDIDATES_PER_AGENCY = 100

# API에서 가져올 필수 필드
FIELDS = [
    "document_number",
    "publication_date",
    "type",
    "agencies",
    "title",
    "abstract",
    "comments_close_on",
    "effective_on",
    "html_url",
    "significant",
]

# 제조·장비·반도체·전력 실무와 거리가 먼 일상적 행정 규칙을 제외하기 위한 키워드
LOW_PRIORITY_PATTERNS = [
    "air plan approval",
    "state implementation plan",
    "approval and promulgation of air quality",
    "pesticide tolerance",
    "pesticide tolerances",
    "exemption from the requirement of a tolerance",
    "tolerance exemption",
    "information collection",
    "paperwork",
    "technical correction",
    "correcting amendment",
    "nomenclature change",
    "hydroelectric",
    "hydropower",
    "fishery",
    "endangered species",
    "delegation of authority",
    "national register of historic",
    "safety zone",
    "drawbridge",
]

# 한국 제조·반도체·로봇·전력·자동차부품 진출 기업에 특히 중요한 우선 키워드
HIGH_PRIORITY_PATTERNS = [
    "semiconductor",
    "export",
    "entity list",
    "commerce control list",
    "chip",
    "quantum",
    "pfas",
    "chemical",
    "hazardous",
    "toxic",
    "tsca",
    "machine",
    "robot",
    "automation",
    "transformer",
    "energy conservation",
    "efficiency standard",
    "motor",
    "battery",
    "electric",
    "grid",
    "safety",
    "workplace",
    "occupational",
    "heat",
    "emission",
    "manufacturing",
    "vehicle",
    "automotive",
    "import",
    "supply chain",
]
ITEMS_PER_AGENCY = 3
CANDIDATES_PER_AGENCY = 15

# API에서 가져올 필수 필드
FIELDS = [
    "document_number",
    "publication_date",
    "type",
    "agencies",
    "title",
    "abstract",
    "comments_close_on",
    "effective_on",
    "html_url",
]

# 제조·장비·반도체·전력 실무와 거리가 먼 일상적 행정 규칙을 후순위로 미루기 위한 키워드
LOW_PRIORITY_PATTERNS = [
    "air plan approval",
    "state implementation plan",
    "approval and promulgation of air quality",
    "pesticide tolerance",
    "pesticide tolerances",
    "exemption from the requirement of a tolerance",
    "information collection",
    "paperwork",
    "technical correction",
    "correcting amendment",
    "nomenclature change",
    "hydroelectric",
    "hydropower",
    "fishery",
    "endangered species",
    "delegation of authority",
]


def build_ssl_context() -> ssl.SSLContext:
    """macOS 및 Linux 환경에서도 안전하게 HTTPS 요청이 되도록 SSL 컨텍스트를 생성합니다."""
    try:
        import certifi  # type: ignore

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def is_low_priority_noise(doc: dict) -> bool:
    """제조·설비·수출통제와 관련이 낮은 일상적 행정 규칙인지 판별합니다."""
    title = (doc.get("title") or "").lower()
    abstract = (doc.get("abstract") or "").lower()
    combined = f"{title} {abstract}"
    return any(pattern in combined for pattern in LOW_PRIORITY_PATTERNS)


def is_high_priority_industrial(doc: dict) -> bool:
    """주요 제조·반도체·전력·안전·수출통제 키워드 또는 주요 규제(significant) 여부를 판별합니다."""
    if doc.get("significant"):
        return True
    title = (doc.get("title") or "").lower()
    abstract = (doc.get("abstract") or "").lower()
    combined = f"{title} {abstract}"
    return any(pattern in combined for pattern in HIGH_PRIORITY_PATTERNS)


def fetch_agency_rules(slug: str, ssl_ctx: ssl.SSLContext) -> list[dict]:
    """특정 기관의 2026년 이후 신설·개정 RULE / PRORULE 후보 문서를 가져옵니다."""
    params: list[tuple[str, str]] = [
        ("per_page", str(CANDIDATES_PER_AGENCY)),
        ("order", "newest"),
        ("conditions[agencies][]", slug),
        ("conditions[type][]", "RULE"),
        ("conditions[type][]", "PRORULE"),
        ("conditions[publication_date][gte]", SINCE_DATE),
    ]
    for field in FIELDS:
        params.append(("fields[]", field))

    query = urllib.parse.urlencode(params)
    url = f"{API_URL}?{query}"

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "US-Reg-Radar/1.0 (+https://www.federalregister.gov)",
            "Accept": "application/json",
        },
    )

    try:
        with urllib.request.urlopen(req, context=ssl_ctx, timeout=20) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            return payload.get("results", []) or []
    except urllib.error.HTTPError as e:
        print(f"  ⚠️ API 응답 오류 ({slug}): HTTP {e.code}")
        return []
    except urllib.error.URLError as e:
        print(f"  ⚠️ 네트워크/SSL 오류 ({slug}): {e.reason}")
        return []
    except Exception as e:
        print(f"  ⚠️ 예기치 못한 오류 ({slug}): {e}")
        return []


def detect_existing_format(path: Path) -> tuple[str, str | None, bool]:
    """
    기존 raw_us_regs.json이 있다면 최상위 구조와 agencies 형식을 파악하고,
    파일이 없는 새 환경(GitHub Actions 등)에서는 항상 {"results": [...]} 형식을 기본으로 사용합니다.
    """
    if not path.exists():
        return ("dict", "results", True)

    try:
        with path.open("r", encoding="utf-8") as f:
            existing = json.load(f)
    except Exception:
        return ("dict", "results", True)

    container_type = "dict"
    dict_key = "results"
    sample_list = []

    if isinstance(existing, list):
        sample_list = existing
    elif isinstance(existing, dict):
        for key in ("results", "documents", "items", "data"):
            if isinstance(existing.get(key), list):
                dict_key = key
                sample_list = existing[key]
                break
        if not sample_list:
            for k, v in existing.items():
                if isinstance(v, list):
                    dict_key = k
                    sample_list = v
                    break

    # 기존 파일에서 agencies가 문자열 리스트였는지 딕셔너리 리스트였는지 확인
    agencies_as_strings = True
    if sample_list and isinstance(sample_list[0], dict):
        ag = sample_list[0].get("agencies")
        if isinstance(ag, list) and ag and isinstance(ag[0], dict):
            agencies_as_strings = False

    return (container_type, dict_key, agencies_as_strings)


def format_document(doc: dict, target_code: str, agencies_as_strings: bool) -> dict:
    """API 응답 문서를 깔끔하고 일관된 필드로 정리합니다."""
    raw_agencies = doc.get("agencies") or []
    if agencies_as_strings:
        cleaned_agencies = []
        for ag in raw_agencies:
            if isinstance(ag, dict):
                name = ag.get("name") or ag.get("raw_name") or ag.get("slug") or ""
            else:
                name = str(ag)
            if name and name not in cleaned_agencies:
                cleaned_agencies.append(name)
        agencies_value = cleaned_agencies
    else:
        agencies_value = raw_agencies

    return {
        "document_number": doc.get("document_number"),
        "target_agency": target_code,
        "publication_date": doc.get("publication_date"),
        "type": doc.get("type"),
        "agencies": agencies_value,
        "title": doc.get("title"),
        "abstract": doc.get("abstract"),
        "comments_close_on": doc.get("comments_close_on"),
        "effective_on": doc.get("effective_on"),
        "html_url": doc.get("html_url"),
        "significant": bool(doc.get("significant")),
    }


def main():
    print(f"🇺🇸 미국 Federal Register 2026년 신설·개정 핵심 규제({SINCE_DATE} 이후) 수집을 시작합니다...\n")

    container_type, dict_key, agencies_as_strings = detect_existing_format(OUTPUT_FILE)
    ssl_ctx = build_ssl_context()

    collected: list[dict] = []
    seen_doc_nums: set[str] = set()

    for code, slug in TARGET_AGENCIES:
        print(f"🔎 [{code}] {SINCE_DATE} 이후 RULE / PRORULE 조회 중...")
        candidates = fetch_agency_rules(slug, ssl_ctx)

        # 지역 공기질 계획·농약 허용치 등 일상적 행정 잡음 제거
        non_noise = [d for d in candidates if not is_low_priority_noise(d)]
        # 제조·수출·안전 핵심 규제 우선 + 최신 발표일 순 정렬
        non_noise.sort(
            key=lambda d: (
                1 if is_high_priority_industrial(d) else 0,
                d.get("publication_date") or "",
            ),
            reverse=True,
        )

        # 비잡음 문서가 너무 적은 기관(예: 3건 미만)만 후보에서 최소 보충
        if len(non_noise) < 3:
            fallback = [d for d in candidates if is_low_priority_noise(d)]
            ordered = non_noise + fallback[: (3 - len(non_noise))]
        else:
            ordered = non_noise

        picked_count = 0
        for doc in ordered:
            if picked_count >= ITEMS_PER_AGENCY:
                break
            doc_num = doc.get("document_number") or doc.get("html_url") or doc.get("title")
            if doc_num in seen_doc_nums:
                continue
            seen_doc_nums.add(doc_num)
            formatted = format_document(doc, code, agencies_as_strings)
            collected.append(formatted)
            picked_count += 1
            print(
                f"   ✓ [{formatted['type']}] {formatted['publication_date']} | "
                f"{(formatted['title'] or '')[:72]}"
            )

        print(f"   → [{code}] 총 {picked_count}건 선별 완료 (전체 2026년 후보 {len(candidates)}건 중)\n")

    if not collected:
        print("❌ 수집된 문서가 없습니다. 인터넷 연결 상태를 확인해 주세요.")
        sys.exit(1)

    # 최신 발표일 순으로 정렬
    collected.sort(key=lambda x: x.get("publication_date") or "", reverse=True)

    # 항상 {"results": [...]} 형식의 딕셔너리로 저장
    output_payload = {
        "fetched_at": datetime.now().isoformat(timespec="seconds"),
        "since_date": SINCE_DATE,
        "filter": f"RULE & PRORULE since {SINCE_DATE} across OSHA, BIS, EPA, DOE",
        "count": len(collected),
        dict_key or "results": collected,
    }

    with OUTPUT_FILE.open("w", encoding="utf-8") as f:
        json.dump(output_payload, f, ensure_ascii=False, indent=2)

    print(f"✅ 완료! 2026년 이후 핵심 규제 총 {len(collected)}건을 저장했습니다.")
    print(f"📄 저장 위치: {OUTPUT_FILE}")
    print("👉 다음 단계: python3 summarize_us_regs.py 를 실행해 AI 요약을 업데이트하세요!")


if __name__ == "__main__":
    main()
