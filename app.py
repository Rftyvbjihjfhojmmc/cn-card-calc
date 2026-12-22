import os
import json
from typing import Optional
import streamlit as st
from PIL import Image
from pydantic import BaseModel, Field

# ------------------------------------------------------------
# 1. 結構化輸出 Schema (AI 睇圖後強制回傳呢個 JSON 格式)
# ------------------------------------------------------------
class CardExtractResult(BaseModel):
    card_name: str = Field(description="卡牌名稱與編號，例如 Pikachu 095/DP-P")
    card_year: int = Field(description="發行年份，例如 2008 或 2024")
    language: str = Field(default="JPN", description="語言，如 JPN / ENG")
    raw_ask_usd: float = Field(default=0.0, description="截圖見到嘅賣家開價或裸卡價 (USD)")
    psa10_usd: float = Field(default=0.0, description="PSA 10 參考價 (USD)")
    psa9_usd: float = Field(default=0.0, description="PSA 9 參考價 (USD)")
    psa8_usd: float = Field(default=0.0, description="PSA 8 參考價 (USD)")
    psa7_usd: float = Field(default=0.0, description="PSA 7 參考價 (USD)")
    suggested_tier: str = Field(default="10", description="初步建議檔位: 10+ | 10 | below_10")
    visual_note: str = Field(default="", description="一句簡短品相/視覺觀察備註")


# ------------------------------------------------------------
# 2. AI 視覺抽取函數 (支援真實 Gemini API / 無 Key 自動 Mock)
# ------------------------------------------------------------
def extract_card_from_image(image: Image.Image, api_key: str) -> CardExtractResult:
    if not api_key:
        # Mock 示範模式：未填 API Key 時都畀你試晒成個流程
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
            visual_note="示範模式：填寫側邊欄 GEMINI_API_KEY 即可啟動真實睇圖抽取。",
        )

    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    prompt = (
        "請分析呢張卡牌相片或報價截圖，盡量抽出以下欄位（金額統一換算為 USD；"
        "如截圖無該級別價錢請填 0）：卡名與編號、發行年份、語言、裸卡開價、"
        "PSA 10 / 9 / 8 / 7 價格、初步品相建議（'10+'、'10' 或 'below_10'）及一句簡短備註。"
    )

    response = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=[prompt, image],
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=CardExtractResult,
        ),
    )
    data = json.loads(response.text)
    return CardExtractResult(**data)


# ------------------------------------------------------------
# 3. 核心決策計算 (舊卡 vs 新卡分層折讓 + 多幣種)
# ------------------------------------------------------------
def calculate_decision(
    raw_ask_usd: float,
    psa10: float, psa9: float, psa8: float, psa7: float,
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
    alphas = vintage_alphas if is_vintage else modern_alphas
    alpha = alphas[grade_tier]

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
        signal, color = "🟢 值得買（達標）", "green"
    elif roi_pct >= 15.0:
        signal, color = "🟡 可還價（未達目標）", "orange"
    else:
        signal, color = "🔴 建議放棄（空間不足）", "red"

    return {
        "era": era_label,
        "alpha": alpha,
        "anchor_usd": anchor_usd,
        "net_sale_usd": net_sale_usd,
        "total_cost_usd": total_cost_usd,
        "profit_usd": profit_usd,
        "roi_pct": roi_pct,
        "max_buy_usd": max_buy_usd,
        "signal": signal,
        "color": color,
    }


def fmt_money(usd_val: float, curr: str, fx_hkd: float, fx_rmb: float) -> str:
    if curr == "HKD":
        return f"HK${usd_val * fx_hkd:,.1f}"
    if curr == "RMB":
        return f"¥{usd_val * fx_rmb:,.1f}"
    return f"${usd_val:,.2f}"


# ------------------------------------------------------------
# 4. Streamlit 介面
# ------------------------------------------------------------
st.set_page_config(page_title="大陸評分 AI 識卡買入器", page_icon="🃏", layout="wide")
st.title("🃏 大陸評分 AI 識卡買入器")
st.caption("上傳卡相 / 報價截圖 → 結構化抽取 → 自動套用舊卡／新卡折讓係數計出 ROI 與最高出價")

# 初始化 session_state
if "extracted" not in st.session_state:
    st.session_state.extracted = CardExtractResult(
        card_name="尚未上傳（可先用右邊手動微調）",
        card_year=2008,
        raw_ask_usd=25.0,
        psa10_usd=600.0,
        psa9_usd=140.0,
        psa8_usd=90.0,
        psa7_usd=65.0,
        suggested_tier="10",
    )

# 側邊欄：全域參數
with st.sidebar:
    st.header("⚙️ 全域設定")
    api_key = st.text_input(
        "GEMINI_API_KEY（留空用示範模式）",
        value=os.getenv("GEMINI_API_KEY", ""),
        type="password",
    )
    display_curr = st.radio("顯示幣種", ["USD", "HKD", "RMB"], horizontal=True)
    c1, c2 = st.columns(2)
    fx_hkd = c1.number_input("HKD / USD", value=7.78, step=0.01)
    fx_rmb = c2.number_input("RMB / USD", value=7.25, step=0.01)

    st.divider()
    vintage_cutoff = st.number_input("舊卡年份分界（≤ 呢年當舊卡）", value=2016, step=1)
    target_roi = st.number_input("目標 ROI (%)", value=35.0, step=1.0)
    grade_fee = st.number_input("大陸評分費 (USD)", value=8.0, step=0.5)
    ship_fee = st.number_input("運費攤分 (USD)", value=2.0, step=0.5)
    plat_fee = st.number_input("平台手續費 (%)", value=13.0, step=0.5)

    st.subheader("舊卡折讓係數 α")
    v1, v2, v3 = st.columns(3)
    vintage_alphas = {
        "10+": v1.number_input("舊 10+", value=0.25, step=0.01),
        "10": v2.number_input("舊 10", value=0.18, step=0.01),
        "below_10": v3.number_input("舊 <10", value=0.12, step=0.01),
    }

    st.subheader("新卡折讓係數 α")
    m1, m2, m3 = st.columns(3)
    modern_alphas = {
        "10+": m1.number_input("新 10+", value=0.60, step=0.01),
        "10": m2.number_input("新 10", value=0.45, step=0.01),
        "below_10": m3.number_input("新 <10", value=0.30, step=0.01),
    }

# 主畫面：左右雙欄
left, right = st.columns([1, 1.2], gap="large")

with left:
    st.subheader("1. 上傳卡相或報價截圖")
    uploaded = st.file_uploader("支援 JPG / PNG / WEBP", type=["jpg", "jpeg", "png", "webp"])
    if uploaded:
        img = Image.open(uploaded)
        st.image(img, use_container_width=True)
        if st.button("🤖 AI 自動抽取欄位", type="primary", use_container_width=True):
            with st.spinner("正在辨識卡片與價格..."):
                try:
                    res = extract_card_from_image(img, api_key.strip())
                    st.session_state.extracted = res
                    st.success("抽取完成！請喺右邊核對後拍板。")
                except Exception as e:
                    st.error(f"抽取失敗：{e}")
    else:
        st.info("未上傳圖片亦可直接喺右邊調校數值測試計算。")

with right:
    st.subheader("2. 核對資料與揀選品相檔位")
    ext: CardExtractResult = st.session_state.extracted

    card_name = st.text_input("卡名 / 編號", value=ext.card_name)
    r1, r2 = st.columns(2)
    card_year = r1.number_input("發行年份", value=int(ext.card_year), step=1)
    raw_ask = r2.number_input("賣家開價 / 裸卡價 (USD)", value=float(ext.raw_ask_usd), step=0.5)

    p1, p2, p3, p4 = st.columns(4)
    psa10 = p1.number_input("PSA 10", value=float(ext.psa10_usd), step=1.0)
    psa9 = p2.number_input("PSA 9", value=float(ext.psa9_usd), step=1.0)
    psa8 = p3.number_input("PSA 8", value=float(ext.psa8_usd), step=1.0)
    psa7 = p4.number_input("PSA 7", value=float(ext.psa7_usd), step=1.0)

    tier_map = {"大陸 10+": "10+", "大陸 10": "10", "畀唔到 10 分": "below_10"}
    default_idx = ["10+", "10", "below_10"].index(ext.suggested_tier) if ext.suggested_tier in ("10+", "10", "below_10") else 1
    tier_label = st.radio("你判斷嘅最終品相", list(tier_map.keys()), index=default_idx, horizontal=True)
    grade_tier = tier_map[tier_label]

    if ext.visual_note:
        st.caption(f"AI 備註：{ext.visual_note}")

    st.divider()
    decision = calculate_decision(
        raw_ask_usd=raw_ask,
        psa10=psa10, psa9=psa9, psa8=psa8, psa7=psa7,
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

    st.markdown(f"### {decision['signal']}")
    st.caption(f"自動判斷：**{decision['era']}** · 套用折讓係數 **α = {decision['alpha']:.2f}**")

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("預期 ROI", f"{decision['roi_pct']:.1f}%")
    k2.metric("最高建議出價", fmt_money(decision["max_buy_usd"], display_curr, fx_hkd, fx_rmb))
    k3.metric("折讓後淨賣出價", fmt_money(decision["net_sale_usd"], display_curr, fx_hkd, fx_rmb))
    k4.metric(
        "預期利潤",
        fmt_money(decision["profit_usd"], display_curr, fx_hkd, fx_rmb),
        delta=f"成本 {fmt_money(decision['total_cost_usd'], display_curr, fx_hkd, fx_rmb)}",
        delta_color="off",
    )