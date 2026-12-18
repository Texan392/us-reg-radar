#!/usr/bin/env python3
"""
raw_us_regs.json에 수집된 미국 Federal Register 규제를 Gemini API로 분석·요약하여
summarized_us_regs.json에 저장합니다.

주요 기능:
- 외부 패키지 설치 불필요 (파이썬 표준 라이브러리만 사용)
- 스마트 캐시: 이미 요약된 문서(document_number 기준)는 재요약하지 않고 즉시 재사용
- 자동 아카이브: 기존에 요약해 둔 2026년 이후 규제를 유지하면서 신규 규제를 누적 추가
- 중간 자동 저장: 문서 1건씩 요약할 때마다 파일 저장 (중단되어도 다음 실행 때 이어서 처리)
- 429/503 일시 오류 자동 재시도 및 모델 자동 폴백
"""

import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
RAW_PATH = BASE_DIR / "raw_us_regs.json"
OUT_PATH = BASE_DIR / "summarized_us_regs.json"
ENV_PATH = BASE_DIR / ".env"

ARCHIVE_SINCE = "2026-01-01"
DISCLAIMER = (
    "※ 공개된 미국 연방관보(Federal Register) 기반 모니터링 요약이며 "
    "법률·인증 자문이 아닙니다. 중요한 의사결정 전 반드시 공식 원문을 확인하세요."
)

# 안정적인 경량 모델 우선 + 혼잡(503) 시 자동 폴백
DEFAULT_MODELS = [
    "gemini-2.5-flash-lite",
    "gemini-2.5-flash",
    "gemini-3.5-flash-lite",
]
ALLOWED_INDUSTRIES = {
    "semiconductor",
    "robotics_machinery",
    "power_electrical",
    "auto_ev_parts",
}
ALLOWED_RELEVANCE = {"HIGH", "MEDIUM", "LOW"}


def build_ssl_context() -> ssl.SSLContext:
    """macOS 및 Linux(GitHub Actions)에서 안전하게 HTTPS 통신하도록 SSL 컨텍스트를 생성합니다."""
    try:
        import certifi  # type: ignore

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def read_api_key() -> str:
    """환경변수 또는 .env 파일에서 GEMINI_API_KEY를 읽어옵니다."""
    key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if not key and ENV_PATH.exists():
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            k, v = stripped.split("=", 1)
            if k.strip() == "GEMINI_API_KEY":
                key = v.strip().strip('"').strip("'")
                break

    if not key:
        sys.exit("❌ GEMINI_API_KEY를 찾을 수 없습니다. .env 파일 또는 GitHub Secrets를 확인해 주세요.")
    return key


def doc_key(doc: dict) -> str:
    """문서를 고유하게 식별하는 키(document_number 우선, 없으면 html_url)를 반환합니다."""
    return str(doc.get("document_number") or doc.get("html_url") or doc.get("title") or "").strip()


def load_raw_documents() -> list[dict]:
    """raw_us_regs.json이 리스트이든 딕셔너리이든 안전하게 문서 목록을 불러옵니다."""
    if not RAW_PATH.exists():
        sys.exit(f"❌ {RAW_PATH.name} 파일이 없습니다. 먼저 fetch_us_regs.py를 실행해 주세요.")

    with RAW_PATH.open("r", encoding="utf-8") as f:
        payload = json.load(f)

    if isinstance(payload, list):
        docs = payload
    elif isinstance(payload, dict):
        docs = []
        for k in ("results", "documents", "items", "data"):
            if isinstance(payload.get(k), list):
                docs = payload[k]
                break
    else:
        docs = []

    if not docs:
        sys.exit(f"❌ {RAW_PATH.name} 안에 문서가 없습니다. fetch_us_regs.py 실행 결과를 확인해 주세요.")
    return docs


def is_valid_cached_item(item: dict) -> bool:
    """캐시된 항목이 정상적으로 AI 요약이 완료된 데이터인지 확인합니다."""
    if not isinstance(item, dict):
        return False
    title_ko = str(item.get("title_ko") or "").strip()
    summary_ko = item.get("summary_ko")
    has_summary = (
        (isinstance(summary_ko, list) and len(summary_ko) > 0)
        or (isinstance(summary_ko, str) and len(summary_ko.strip()) > 0)
    )
    return bool(title_ko and has_summary)


def load_existing_cache() -> dict[str, dict]:
    """기존 summarized_us_regs.json에서 이미 요약 완료된 문서를 캐시로 읽어옵니다."""
    if not OUT_PATH.exists():
        return {}

    try:
        with OUT_PATH.open("r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return {}

    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = []
        for k in ("documents", "results", "items", "summaries", "data"):
            if isinstance(data.get(k), list):
                items = data[k]
                break
    else:
        items = []

    cache: dict[str, dict] = {}
    for item in items:
        if not is_valid_cached_item(item):
            continue
        k = doc_key(item)
        if k:
            cache[k] = item
    return cache


def format_agencies_text(raw_agencies) -> str:
    """기관 목록을 프롬프트용 문자열로 변환합니다."""
    if not raw_agencies:
        return "Unknown U.S. Agency"
    if isinstance(raw_agencies, str):
        return raw_agencies
    names = []
    for ag in raw_agencies:
        if isinstance(ag, dict):
            n = ag.get("name") or ag.get("raw_name") or ag.get("slug") or ""
        else:
            n = str(ag)
        if n and n not in names:
            names.append(n)
    return ", ".join(names) if names else "Unknown U.S. Agency"


def build_prompt(doc: dict) -> str:
    """원문 메타데이터와 요약(abstract)만 근거로 사실 기반 브리핑을 요청하는 프롬프트를 생성합니다."""
    agencies_str = format_agencies_text(doc.get("agencies"))
    return f"""You are a regulatory compliance analyst summarizing U.S. Federal Register notices for Korean manufacturing, semiconductor, robotics, power/electrical, and automotive/EV parts companies entering or operating in the U.S.

STRICT RULES:
1. Use ONLY the facts present in the metadata and abstract below. Never invent dates, thresholds, penalties, or legal interpretations.
2. This is an informational monitoring summary, NOT legal advice.
3. Return ONLY valid JSON matching this exact schema:
{{
  "industry_tags": ["semiconductor" | "robotics_machinery" | "power_electrical" | "auto_ev_parts"],
  "relevance": "HIGH" | "MEDIUM" | "LOW",
  "title_ko": "간결하고 정확한 한국어 제목",
  "summary_ko": [
    "무엇이 신설·개정되는지 핵심 사실 1줄",
    "시행일 및 의견마감일 (원문에 없으면 '명시된 시행일·마감일 없음')",
    "한국 제조·진출 기업 실무 체크포인트 (직접 영향이 불명확하면 원문 확인 권고)"
  ],
  "summary_en": [
    "Concise English sentence 1 explaining what the rule does based on the abstract.",
    "Concise English sentence 2 noting key dates and operational scope."
  ]
}}

TAGGING RULES:
- Include only tags from ["semiconductor", "robotics_machinery", "power_electrical", "auto_ev_parts"] that genuinely apply; otherwise use [].
- Set relevance to "HIGH" if it directly impacts U.S.-bound industrial equipment, semiconductors, export controls, workplace safety standards, industrial chemicals/PFAS, or power/electrical efficiency. Set "MEDIUM" for indirect/broader manufacturing compliance, and "LOW" for unrelated or purely administrative matters.

DOCUMENT DATA:
- Agency: {agencies_str}
- Type: {doc.get("type") or "Unknown"}
- Publication Date: {doc.get("publication_date") or "N/A"}
- Effective Date: {doc.get("effective_on") or "None"}
- Comments Close On: {doc.get("comments_close_on") or "None"}
- Title: {doc.get("title") or ""}
- Abstract: {doc.get("abstract") or "(No abstract provided in Federal Register metadata.)"}
"""


def parse_json_response(text: str) -> dict:
    """모델 응답 텍스트에서 JSON 객체만 안전하게 파싱합니다."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


def call_gemini(api_key: str, prompt: str, models: list[str], ssl_ctx: ssl.SSLContext) -> dict:
    """Gemini REST API를 호출하며 429/503 일시 오류 및 모델 폴백을 자동 처리합니다."""
    last_error = None

    for model in models:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{urllib.parse.quote(model, safe='')}:generateContent?key={urllib.parse.quote(api_key, safe='')}"
        )
        body = json.dumps(
            {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0.2,
                    "responseMimeType": "application/json",
                },
            }
        ).encode("utf-8")

        for attempt in range(1, 3):
            req = urllib.request.Request(
                url,
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, context=ssl_ctx, timeout=45) as resp:
                    raw = json.loads(resp.read().decode("utf-8"))
                candidates = raw.get("candidates") or []
                if not candidates:
                    raise RuntimeError(f"빈 응답 수신: {raw}")
                parts = candidates[0].get("content", {}).get("parts") or []
                text = "".join(str(p.get("text") or "") for p in parts)
                return parse_json_response(text)

            except urllib.error.HTTPError as e:
                err_body = ""
                try:
                    err_body = e.read().decode("utf-8", errors="ignore")[:300]
                except Exception:
                    pass
                last_error = f"HTTP {e.code} ({model}): {err_body}"

                # 404(모델 없음)이면 즉시 다음 폴백 모델로 전환
                if e.code == 404:
                    print(f"   ↪ 모델 {model} 미지원(404) - 다음 모델로 전환합니다.")
                    break
                # 429(속도 제한) / 500 / 503(혼잡)이면 짧게 재시도 후 다음 모델로 전환
                if e.code in (429, 500, 502, 503, 504):
                    wait_sec = 4 * attempt
                    print(f"   ⏳ 일시 제한/혼잡(HTTP {e.code}, {model}) - {wait_sec}초 후 재시도 ({attempt}/2)...")
                    time.sleep(wait_sec)
                    continue
                # 400/401/403 등 키·요청 오류는 바로 실패 처리
                raise RuntimeError(last_error) from e

            except Exception as e:
                last_error = f"{type(e).__name__} ({model}): {e}"
                if attempt < 2:
                    wait_sec = 3 * attempt
                    print(f"   ⏳ 응답 처리 오류 - {wait_sec}초 후 재시도 ({attempt}/2): {e}")
                    time.sleep(wait_sec)

    raise RuntimeError(f"모든 모델 호출 실패: {last_error}")


def merge_result(doc: dict, analysis: dict) -> dict:
    """원본 메타데이터와 AI 분석 결과를 깔끔하게 합칩니다."""
    raw_tags = analysis.get("industry_tags") or []
    if isinstance(raw_tags, str):
        raw_tags = [raw_tags]
    tags = [str(t).strip().lower() for t in raw_tags if str(t).strip().lower() in ALLOWED_INDUSTRIES]

    rel = str(analysis.get("relevance") or "LOW").strip().upper()
    if rel not in ALLOWED_RELEVANCE:
        rel = "LOW"

    summary_ko = analysis.get("summary_ko") or []
    if isinstance(summary_ko, str):
        summary_ko = [s.strip() for s in summary_ko.splitlines() if s.strip()]
    summary_en = analysis.get("summary_en") or []
    if isinstance(summary_en, str):
        summary_en = [s.strip() for s in summary_en.splitlines() if s.strip()]

    return {
        "document_number": doc.get("document_number") or "",
        "target_agency": doc.get("target_agency") or "",
        "publication_date": doc.get("publication_date") or "",
        "type": doc.get("type") or "",
        "agencies": doc.get("agencies") or [],
        "title": doc.get("title") or "",
        "abstract": doc.get("abstract") or "",
        "comments_close_on": doc.get("comments_close_on") or "",
        "effective_on": doc.get("effective_on") or "",
        "html_url": doc.get("html_url") or "",
        "significant": bool(doc.get("significant")),
        "industry_tags": tags,
        "relevance": rel,
        "title_ko": str(analysis.get("title_ko") or doc.get("title") or "").strip(),
        "summary_ko": [str(x).strip() for x in summary_ko if str(x).strip()],
        "summary_en": [str(x).strip() for x in summary_en if str(x).strip()],
    }


def save_output(items_map: dict[str, dict]) -> None:
    """요약 완료된 2026년 이후 문서를 최신순으로 정렬하여 summarized_us_regs.json에 저장합니다."""
    docs = list(items_map.values())
    docs.sort(key=lambda x: x.get("publication_date") or "", reverse=True)

    payload = {
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "archive_since": ARCHIVE_SINCE,
        "disclaimer": DISCLAIMER,
        "count": len(docs),
        "documents": docs,
    }
    with OUT_PATH.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def main() -> None:
    api_key = read_api_key()
    raw_docs = load_raw_documents()
    cache = load_existing_cache()
    ssl_ctx = build_ssl_context()

    # 환경변수로 지정된 모델이 있다면 최우선으로 사용
    env_model = (os.environ.get("GEMINI_MODEL") or "").strip()
    models = ([env_model] + [m for m in DEFAULT_MODELS if m != env_model]) if env_model else list(DEFAULT_MODELS)

    print(DISCLAIMER)
    print(f"📦 수집된 문서 {len(raw_docs)}건 | 기존 요약 캐시 {len(cache)}건 로드 완료\n")

    # 2026년 이후 기존 캐시 문서도 아카이브로 유지
    merged_map: dict[str, dict] = {}
    for k, cached_item in cache.items():
        pub = str(cached_item.get("publication_date") or "")
        if not pub or pub >= ARCHIVE_SINCE:
            merged_map[k] = cached_item

    reused_count = 0
    new_success_count = 0
    new_fail_count = 0

    for idx, doc in enumerate(raw_docs, start=1):
        key = doc_key(doc)
        title = doc.get("title") or "(제목 없음)"

        # 이미 요약해 둔 문서는 API를 다시 부르지 않고 재사용
        if key in cache:
            cached_copy = dict(cache[key])
            # 시행일·의견마감일·URL 등 메타데이터 최신화
            for meta_k in ("publication_date", "effective_on", "comments_close_on", "html_url", "type", "agencies"):
                if doc.get(meta_k):
                    cached_copy[meta_k] = doc[meta_k]
            merged_map[key] = cached_copy
            reused_count += 1
            print(f"[{idx}/{len(raw_docs)}] ⚡ 캐시 재사용: {title[:65]}")
            continue

        print(f"[{idx}/{len(raw_docs)}] 🤖 AI 요약 중: {title[:65]}")
        try:
            analysis = call_gemini(api_key, build_prompt(doc), models, ssl_ctx)
            result = merge_result(doc, analysis)
            merged_map[key] = result
            new_success_count += 1
            # 1건 완료할 때마다 즉시 저장 (중단되어도 다음 실행 때 이어서 처리)
            save_output(merged_map)
            print(f"   ✓ 완료 [{result['relevance']}] {result['title_ko'][:55]}")
            time.sleep(1.5)
        except Exception as e:
            new_fail_count += 1
            print(f"   ⚠️ 요약 실패 (다음 실행 시 자동 재시도): {e}")

    save_output(merged_map)
    print("\n" + "=" * 56)
    print(f"✅ 저장 완료: {OUT_PATH.name} (총 {len(merged_map)}건 아카이브)")
    print(f"   • 캐시 재사용: {reused_count}건 / 신규 AI 요약 성공: {new_success_count}건 / 실패: {new_fail_count}건")

    # 신규 요약이 전부 실패하고 저장된 문서도 없다면 오류 종료
    if new_fail_count > 0 and new_success_count == 0 and reused_count == 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
