import io
import os
import re
import json
import time
import base64
import requests
import streamlit as st
from PIL import Image
from pydantic import BaseModel, Field

DEFAULT_MODELS = [
    "nvidia/nemotron-3.5-super-vl:free",
    "openrouter/free",
]


class CardExtractResult(BaseModel):
    card_name: str = Field(default="UNKNOWN")
    card_year: int = Field(default=2020)
    language: str = Field(default="JPN")
    raw_ask_usd: float = Field(default=0.0)
    psa10_usd: float = Field(default=0.0)
    psa9_usd: float = Field(default=0.0)
    psa8_usd: float = Field(default=0.0)
    psa7_usd: float = Field(default=0.0)
    suggested_tier: str = Field(default="10")
    visual_note: str = Field(default="")


def _image_to_data_url(image: Image.Image) -> str:
    img = image.convert("RGB")
    img.thumbnail((1400, 1400))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=88)
    b64 = base64.b64encode(buf.getvalue()).decode("utf-8")
    return f"data:image/jpeg;base64,{b64}"


def _extract_json_object(text: str) -> dict:
    text = text.strip()
    if text.startswith("```"):
        lines = [ln for ln in text.splitlines() if not ln.strip().startswith("```")]
        text = "\n".join(lines).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        text = text[start : end + 1]
    return json.loads(text)


def _post_openrouter_with_retry(payload: dict, api_key: str, max_retries: int = 2) -> dict:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://share.streamlit.io",
        "X-Title": "cn-card-calc",
    }
    last_err = None
    for attempt in range(max_retries + 1):
        resp = requests.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers=headers,
            json=payload,
            timeout=45,
        )
        if resp.status_code in (429, 502, 503, 504):
            last_err = requests.HTTPError(
                f"{resp.status_code} {resp.reason}: {resp.text[:180]}",
                response=resp,
            )
            if attempt < max_retries:
                time.sleep(1.2 * (2**attempt))
                continue
            raise last_err
        resp.raise_for_status()
        return resp.json()
    raise last_err


def parse_text_fallback(note_text: str, current: CardExtractResult) -> CardExtractResult:
    """免 AI 兜底：從貼入嘅文字／PriceCharting 複製內容抽出價格與年份。"""
    def find_price(labels: list[str]) -> float | None:
        for lbl in labels:
            m = re.search(
                rf"{lbl}\s*[:：=]?\s*(?:US\$|HK\$|¥|\$)?\s*([0-9]+(?:\.[0-9]+)?)",
                note_text,
                flags=re.IGNORECASE,
            )
            if m:
                return float(m.group(1))
        return None

    year_match = re.search(r"\b(199\d|20[0-2]\d)\b", note_text)
    card_year = int(year_match.group(1)) if year_match else current.card_year

    ask = find_price(["ask", "開價", "raw", "ungraded", "裸卡"])
    p10 = find_price(["psa\s*10", "10"])
    p9 = find_price(["psa\s*9", "9"])
    p8 = find_price(["psa\s*8", "8"])
    p7 = find_price(["psa\s*7", "7"])

    first_line = next((ln.strip() for ln in note_text.splitlines() if ln.strip()), current.card_name)
    card_name = first_line[:60] if len(note_text.strip()) > 0 else current.card_name

    tier = current.suggested_tier
    if "10+" in note_text:
        tier = "10+"
    elif re.search(r"唔到\s*10|below\s*10|9\s*分", note_text, flags=re.IGNORECASE):
        tier = "below_10"

    return CardExtractResult(
        card_name=card_name,
        card_year=card_year,
        language="JPN" if re.search(r"jpn|日版|[\u3040-\u30ff]", note_text, re.I) else current.language,
        raw_ask_usd=ask if ask is not None else current.raw_ask_usd,
        psa10_usd=p10 if p10 is not None else current.psa10_usd,
        psa9_usd=p9 if p9 is not None else current.psa9_usd,
        psa8_usd=p8 if p8 is not None else current.psa8_usd,
        psa7_usd=p7 if p7 is not None else current.psa7_usd,
        suggested_tier=tier,
        visual_note="已用免 AI 文字拆解填入，請核對數值。",
    )


def assistant_extract(
    user_text: str,
    image: Image.Image | None,
    api_key: str,
    model: str,
    current: CardExtractResult,
) -> CardExtractResult:
    if not api_key:
        return parse_text_fallback(user_text, current)

    prompt = (
        "你是卡牌買入分析助手。根據用戶提供嘅文字／卡號／PriceCharting 資訊同可選截圖，"
        "只回傳 JSON（唔好加額外解釋），包含欄位："
        "card_name (字串), card_year (整數), language (JPN/ENG/OTHER), "
        "raw_ask_usd (數值), psa10_usd (數值), psa9_usd (數值), psa8_usd (數值), psa7_usd (數值), "
        "suggested_tier ('10+' 或 '10' 或 'below_10'), visual_note (一句簡短分析備註)。"
        "搵唔到嘅價格填 0。"
    )

    content_parts = [{"type": "text", "text": f"{prompt}\n\n用戶輸入：\n{user_text or '（未填文字）'}"}]
    if image is not None:
        content_parts.append({"type": "image_url", "image_url": {"url": _image_to_data_url(image)}})

    candidates = []
    for m in [model.strip() if model else "", *DEFAULT_MODELS]:
        if m and m not in candidates:
            candidates.append(m)

    errors = []
    for m in candidates:
        try:
            payload = _post_openrouter_with_retry(
                {
                    "model": m,
                    "messages": [{"role": "user", "content": content_parts}],
                    "temperature": 0.1,
                },
                api_key=api_key,
                max_retries=2,
            )
            raw_content = payload["choices"][0]["message"]["content"]
            if isinstance(raw_content, list):
                raw_content = " ".join(
                    part.get("text", "") for part in raw_content if isinstance(part, dict)
                )
            data = _extract_json_object(str(raw_content))
            res = CardExtractResult(**data)
            res.visual_note = f"[{m}] {res.visual_note}".strip()
            return res
        except Exception as e:
            errors.append(f"{m}: {e}")

    raise RuntimeError("AI 暫時未能回應（多數係免費節點 503），可改用「免 AI 拆解文字」： " + " | ".join(errors))


def calculate_decision(
    raw_ask_usd: float,
    psa10: float,
    psa9: float,
    psa8: float,
    psa7: float,
    card_year: int,
    grade_tier: str,
    vintage_cutoff_year: int,
    target_roi_pct: float,
    grade_fee_usd: float,
    ship_fee_usd: float,
    platform_fee_pct: float,
    vintage_alphas: dict,
    modern_alphas: dict,
) -> dict:
    is_vintage = card_year <= vintage_cutoff_year
    era_label = "舊卡 Vintage" if is_vintage else "新卡 Modern"
    alpha = (vintage_alphas if is_vintage else modern_alphas)[grade_tier]

    anchor_usd = psa10 if grade_tier in ("10+", "10") else (0.60 * psa9 + 0.30 * psa8 + 0.10 * psa7)
    fee_rate = min(0.99, platform_fee_pct / 100.0)
    net_sale_usd = anchor_usd * alpha * (1.0 - fee_rate)
    total_cost_usd = raw_ask_usd + grade_fee_usd + ship_fee_usd
    profit_usd = net_sale_usd - total_cost_usd
    roi_pct = (profit_usd / total_cost_usd * 100.0) if total_cost_usd > 0 else 0.0

    max_total_cost = net_sale_usd / (1.0 + target_roi_pct / 100.0)
    max_buy_usd = max(0.0, max_total_cost - grade_fee_usd - ship_fee_usd)

    if roi_pct >= target_roi_pct:
        signal = "🟢 值得買（達標）"
    elif roi_pct >= 15.0:
        signal = "🟡 可還價（未達目標）"
    else:
        signal = "🔴 建議放棄（空間不足）"

    return {
        "era": era_label,
        "alpha": alpha,
        "net_sale_usd": net_sale_usd,
        "total_cost_usd": total_cost_usd,
        "profit_usd": profit_usd,
        "roi_pct": roi_pct,
        "max_buy_usd": max_buy_usd,
        "signal": signal,
    }


def fmt_money(usd_val: float, curr: str, fx_hkd: float, fx_rmb: float) -> str:
    if curr == "HKD":
        return f"HK${usd_val * fx_hkd:,.1f}"
    if curr == "RMB":
        return f"¥{usd_val * fx_rmb:,.1f}"
    return f"${usd_val:,.2f}"


st.set_page_config(page_title="大陸評分買入器", page_icon="🃏", layout="centered")
st.title("🃏 大陸評分買入器")

secret_key = ""
secret_model = DEFAULT_MODELS[0]
try:
    secret_key = str(st.secrets.get("OPENROUTER_API_KEY", "") or "")
    secret_model = str(st.secrets.get("OPENROUTER_MODEL", DEFAULT_MODELS[0]) or DEFAULT_MODELS[0])
except Exception:
    secret_key = os.getenv("OPENROUTER_API_KEY", "")
    secret_model = os.getenv("OPENROUTER_MODEL", DEFAULT_MODELS[0])

if "extracted" not in st.session_state:
    st.session_state.extracted = CardExtractResult(
        card_name="PIKACHU 095/DP-P",
        card_year=2008,
        raw_ask_usd=25.0,
        psa10_usd=600.0,
        psa9_usd=140.0,
        psa8_usd=90.0,
        psa7_usd=65.0,
        suggested_tier="10",
    )

display_curr = st.radio("顯示幣種", ["HKD", "USD", "RMB"], horizontal=True)

with st.expander("🤖 1. AI 智能小助手（貼卡號／PriceCharting 截圖）", expanded=True):
    assistant_text = st.text_area(
        "輸入卡號、年份、開價或 PriceCharting 數值",
        placeholder="例：095/DP-P 2008 JPN, ask $25, PSA10 $600, PSA9 $140, PSA8 $90, PSA7 $65",
        height=95,
    )
    uploaded = st.file_uploader("可選：上載 PriceCharting 截圖（JPG/PNG/WEBP）", type=["jpg", "jpeg", "png", "webp"])
    img_obj = None
    if uploaded:
        img_obj = Image.open(uploaded)
        st.image(img_obj, use_container_width=True)

    b1, b2 = st.columns(2)
    run_ai = b1.button("✨ AI 解析並填入", type="primary", use_container_width=True)
    run_local = b2.button("⚡ 免 AI 拆解文字", use_container_width=True)

    if run_ai:
        with st.spinner("小助手分析中..."):
            try:
                active_key = st.session_state.get("custom_or_key", secret_key).strip()
                active_model = st.session_state.get("custom_or_model", secret_model).strip()
                st.session_state.extracted = assistant_extract(
                    assistant_text, img_obj, active_key, active_model, st.session_state.extracted
                )
                st.success("已更新下面欄位與建議。")
            except Exception as e:
                st.error(str(e))

    if run_local:
        st.session_state.extracted = parse_text_fallback(assistant_text, st.session_state.extracted)
        st.info("已用免 AI 規則拆解文字，請核對下面數值。")

ext: CardExtractResult = st.session_state.extracted
st.subheader("2. 核對與揀選品相")

tier_map = {"大陸 10+": "10+", "大陸 10": "10", "畀唔到 10 分": "below_10"}
default_idx = (
    ["10+", "10", "below_10"].index(ext.suggested_tier)
    if ext.suggested_tier in ("10+", "10", "below_10")
    else 1
)
tier_label = st.radio("最終品相判斷", list(tier_map.keys()), index=default_idx, horizontal=True)
grade_tier = tier_map[tier_label]

card_name = st.text_input("卡名 / 編號", value=ext.card_name)
c1, c2 = st.columns(2)
card_year = c1.number_input("發行年份", value=int(ext.card_year), step=1)
raw_ask = c2.number_input("賣家開價 (USD)", value=float(ext.raw_ask_usd), step=0.5)

p1, p2 = st.columns(2)
psa10 = p1.number_input("PSA 10 (USD)", value=float(ext.psa10_usd), step=1.0)
psa9 = p2.number_input("PSA 9 (USD)", value=float(ext.psa9_usd), step=1.0)
p3, p4 = st.columns(2)
psa8 = p3.number_input("PSA 8 (USD)", value=float(ext.psa8_usd), step=1.0)
psa7 = p4.number_input("PSA 7 (USD)", value=float(ext.psa7_usd), step=1.0)

if ext.visual_note:
    st.caption(f"小助手備註：{ext.visual_note}")

with st.expander("⚙️ 進階設定（匯率 / 收費 / 折讓係數 α / OpenRouter）", expanded=False):
    st.session_state.custom_or_key = st.text_input(
        "OPENROUTER_API_KEY（可選填，優先用 Secrets）",
        value=secret_key,
        type="password",
    )
    st.session_state.custom_or_model = st.text_input(
        "OpenRouter Model",
        value=secret_model,
    )
    f1, f2 = st.columns(2)
    fx_hkd = f1.number_input("HKD / USD", value=7.78, step=0.01)
    fx_rmb = f2.number_input("RMB / USD", value=7.25, step=0.01)

    vintage_cutoff = st.number_input("舊卡年份分界（≤ 當舊卡）", value=2016, step=1)
    target_roi = st.number_input("目標 ROI (%)", value=35.0, step=1.0)
    g1, g2, g3 = st.columns(3)
    grade_fee = g1.number_input("評分費 (USD)", value=8.0, step=0.5)
    ship_fee = g2.number_input("運費 (USD)", value=2.0, step=0.5)
    plat_fee = g3.number_input("平台費 (%)", value=13.0, step=0.5)

    st.caption("舊卡 α（預設 0.25 / 0.18 / 0.12）")
    va1, va2, va3 = st.columns(3)
    vintage_alphas = {
        "10+": va1.number_input("舊10+", value=0.25, step=0.01),
        "10": va2.number_input("舊10", value=0.18, step=0.01),
        "below_10": va3.number_input("舊<10", value=0.12, step=0.01),
    }

    st.caption("新卡 α（預設 0.60 / 0.45 / 0.30）")
    ma1, ma2, ma3 = st.columns(3)
    modern_alphas = {
        "10+": ma1.number_input("新10+", value=0.60, step=0.01),
        "10": ma2.number_input("新10", value=0.45, step=0.01),
        "below_10": ma3.number_input("新<10", value=0.30, step=0.01),
    }

decision = calculate_decision(
    raw_ask_usd=raw_ask,
    psa10=psa10,
    psa9=psa9,
    psa8=psa8,
    psa7=psa7,
    card_year=card_year,
    grade_tier=grade_tier,
    vintage_cutoff_year=vintage_cutoff,
    target_roi_pct=target_roi,
    grade_fee_usd=grade_fee,
    ship_fee_usd=ship_fee,
    platform_fee_pct=plat_fee,
    vintage_alphas=vintage_alphas,
    modern_alphas=modern_alphas,
)

st.divider()
st.subheader(decision["signal"])
st.caption(f"{decision['era']} · 套用 α = {decision['alpha']:.2f}")

r1, r2 = st.columns(2)
r1.metric("預期 ROI", f"{decision['roi_pct']:.1f}%")
r2.metric("最高建議出價", fmt_money(decision["max_buy_usd"], display_curr, fx_hkd, fx_rmb))

r3, r4 = st.columns(2)
r3.metric("折讓後淨賣出價", fmt_money(decision["net_sale_usd"], display_curr, fx_hkd, fx_rmb))
r4.metric(
    "預期利潤",
    fmt_money(decision["profit_usd"], display_curr, fx_hkd, fx_rmb),
    delta=f"成本 {fmt_money(decision['total_cost_usd'], display_curr, fx_hkd, fx_rmb)}",
    delta_color="off",
)

if raw_ask > decision["max_buy_usd"]:
    diff_usd = raw_ask - decision["max_buy_usd"]
    st.warning(
        f"小助手建議：現時開價高出目標上限約 {fmt_money(diff_usd, display_curr, fx_hkd, fx_rmb)}，"
        f"想達 {target_roi:.0f}% ROI 建議還價至 {fmt_money(decision['max_buy_usd'], display_curr, fx_hkd, fx_rmb)} 或以下。"
    )
