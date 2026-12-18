#!/usr/bin/env python3
"""
미국 Federal Register 공식 API에서 4개 핵심 기관(OSHA, BIS, EPA, DOE)의
최신 RULE(확정 규칙) 및 PRORULE(입법예고)을 기관별로 균형 있게 수집합니다.

특징:
- 단순 서류 연장(OMB Paperwork)·일상적 공고(Notice) 제외
- 기관별로 3건씩 총 12건 수집 (BIS 수출통제 누락 방지)
- 기존 raw_us_regs.json의 저장 형식(리스트/딕셔너리)을 자동 감지해 호환 유지
- 외부 라이브러리 없이 파이썬 기본 내장 모듈만 사용
"""

import json
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_FILE = BASE_DIR / "raw_us_regs.json"
API_URL = "https://www.federalregister.gov/api/v1/documents.json"

# 4개 핵심 기관과 기관당 수집 건수 (총 12건)
TARGET_AGENCIES = [
    ("OSHA", "occupational-safety-and-health-administration"),
    ("BIS", "industry-and-security-bureau"),
    ("EPA", "environmental-protection-agency"),
    ("DOE", "energy-department"),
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
    """macOS 파이썬 환경에서도 안전하게 HTTPS 요청이 되도록 SSL 컨텍스트를 생성합니다."""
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


def fetch_agency_rules(slug: str, ssl_ctx: ssl.SSLContext) -> list[dict]:
    """특정 기관의 최신 RULE / PRORULE 후보 문서를 가져옵니다."""
    params: list[tuple[str, str]] = [
        ("per_page", str(CANDIDATES_PER_AGENCY)),
        ("order", "newest"),
        ("conditions[agencies][]", slug),
        ("conditions[type][]", "RULE"),
        ("conditions[type][]", "PRORULE"),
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
    기존 raw_us_regs.json이 있다면 summarize_us_regs.py와의 100% 호환을 위해
    최상위 구조(list vs dict 키 이름)와 agencies 형식(str vs dict)을 파악합니다.
    """
    if not path.exists():
        return ("dict", None, True)

    try:
        with path.open("r", encoding="utf-8") as f:
            existing = json.load(f)
    except Exception:
        return ("dict", None, True)

    container_type = "dict"
    dict_key = "results"
    sample_list = []

    if isinstance(existing, list):
        container_type = "list"
        sample_list = existing
    elif isinstance(existing, dict):
        container_type = "dict"
        for key in ("results", "documents", "items", "data"):
            if isinstance(existing.get(key), list):
                dict_key = key
                sample_list = existing[key]
                break
        if dict_key is None:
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
    }


def main():
    print("🇺🇸 미국 Federal Register 핵심 규제(RULE / PRORULE) 수집을 시작합니다...\n")

    container_type, dict_key, agencies_as_strings = detect_existing_format(OUTPUT_FILE)
    ssl_ctx = build_ssl_context()

    collected: list[dict] = []
    seen_doc_nums: set[str] = set()

    for code, slug in TARGET_AGENCIES:
        print(f"🔎 [{code}] 최신 RULE / PRORULE 조회 중...")
        candidates = fetch_agency_rules(slug, ssl_ctx)

        # 1순위: 일상적 잡음이 아닌 핵심 규칙, 2순위: 후보 보충용
        primary = [d for d in candidates if not is_low_priority_noise(d)]
        fallback = [d for d in candidates if is_low_priority_noise(d)]
        ordered = primary + fallback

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

        if picked_count == 0:
            print(f"   ⚠️ [{code}] 조건에 맞는 문서를 가져오지 못했습니다.")
        print()

    if not collected:
        print("❌ 수집된 문서가 없습니다. 인터넷 연결 상태를 확인해 주세요.")
        sys.exit(1)

    # 최신 발표일 순으로 정렬
    collected.sort(key=lambda x: x.get("publication_date") or "", reverse=True)

    # 기존 JSON 최상위 구조와 동일하게 저장
    if container_type == "dict" and dict_key:
        output_payload = {
            "fetched_at": datetime.now().isoformat(timespec="seconds"),
            "filter": "RULE & PRORULE across OSHA, BIS, EPA, DOE",
            "count": len(collected),
            dict_key: collected,
        }
    else:
        output_payload = collected

    with OUTPUT_FILE.open("w", encoding="utf-8") as f:
        json.dump(output_payload, f, ensure_ascii=False, indent=2)

    print(f"✅ 완료! 총 {len(collected)}건의 핵심 규제(RULE/PRORULE)를 저장했습니다.")
    print(f"📄 저장 위치: {OUTPUT_FILE}")
    print("👉 다음 단계: python3 summarize_us_regs.py 를 실행해 AI 요약을 업데이트하세요!")


if __name__ == "__main__":
    main()
