import os
import io
import json
import base64
import requests
import streamlit as st
from PIL import Image
from pydantic import BaseModel, Field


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
    img.thumbnail((1280, 1280))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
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


def extract_card_from_image(
    image: Image.Image, api_key: str, model: str
) -> CardExtractResult:
    if not api_key:
        return CardExtractResult(
            card_name="PIKACHU 095/DP-P (示範)",
            card_year=2008,
            language="JPN",
            raw_ask_usd=25.0,
            psa10_usd=600.0,
            psa9_usd=140.0,
            psa8_usd=90.0,
            psa7_usd=65.0,
            suggested_tier="10",
            visual_note="未填 OPENROUTER_API_KEY，現為示範數值。",
        )

    data_url = _image_to_data_url(image)
    prompt = (
        "分析呢張卡牌相片或報價截圖，只回傳 JSON（唔好加額外解釋），包含以下欄位："
        "card_name (字串), card_year (整數), language (JPN/ENG/OTHER), "
        "raw_ask_usd (數值), psa10_usd (數值), psa9_usd (數值), psa8_usd (數值), psa7_usd (數值), "
        "suggested_tier ('10+' 或 '10' 或 'below_10'), visual_note (一句簡短備註)。"
        "搵唔到嘅價格填 0。"
    )

    resp = requests.post(
        "https://openrouter.ai/api/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://share.streamlit.io",
            "X-Title": "cn-card-calc",
        },
        json={
            "model": model or "openrouter/free",
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                }
            ],
            "temperature": 0.1,
        },
        timeout=45,
    )
    resp.raise_for_status()
    payload = resp.json()
    content = payload["choices"][0]["message"]["content"]
    if isinstance(content, list):
        content = " ".join(
            part.get("text", "") for part in content if isinstance(part, dict)
        )
    data = _extract_json_object(str(content))
    return CardExtractResult(**data)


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

    if grade_tier in ("10+", "10"):
        anchor_usd = psa10
    else:
        anchor_usd = 0.60 * psa9 + 0.30 * psa8 + 0.10 * psa7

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
secret_model = "openrouter/free"
try:
    secret_key = str(st.secrets.get("OPENROUTER_API_KEY", "") or "")
    secret_model = str(st.secrets.get("OPENROUTER_MODEL", "openrouter/free") or "openrouter/free")
except Exception:
    secret_key = os.getenv("OPENROUTER_API_KEY", "")
    secret_model = os.getenv("OPENROUTER_MODEL", "openrouter/free")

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

with st.expander("📸 1. 影卡相 / 傳截圖（AI 自動填價）", expanded=True):
    tab_cam, tab_file = st.tabs(["直接開相機影", "從相簿揀圖"])
    img_source = None
    with tab_cam:
        cam_photo = st.camera_input("影低卡牌或報價頁")
        if cam_photo:
            img_source = cam_photo
    with tab_file:
        uploaded = st.file_uploader("揀 JPG / PNG / WEBP", type=["jpg", "jpeg", "png", "webp"])
        if uploaded:
            img_source = uploaded

    if img_source:
        img = Image.open(img_source)
        st.image(img, use_container_width=True)
        if st.button("🤖 AI 識卡填價", type="primary", use_container_width=True):
            with st.spinner("辨識中..."):
                try:
                    active_key = st.session_state.get("custom_or_key", secret_key).strip()
                    active_model = st.session_state.get("custom_or_model", secret_model).strip()
                    res = extract_card_from_image(img, active_key, active_model)
                    st.session_state.extracted = res
                    st.success("完成！已自動填入下面欄位。")
                except Exception as e:
                    st.error(f"辨識失敗：{e}")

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
    st.caption(f"AI 備註：{ext.visual_note}")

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
