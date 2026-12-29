import os
import json
import time
import warnings
import shutil
import pandas as pd
import numpy as np
import yfinance as yf
import gspread
from google.oauth2.service_account import Credentials
import matplotlib.pyplot as plt

warnings.simplefilter(action='ignore')
pd.options.mode.chained_assignment = None
os.makedirs('charts', exist_ok=True)

# ==========================================
# 1. AUTHENTICATE USING GITHUB SECRETS
# ==========================================
print("Authenticating with Google Service Account...", flush=True)
creds_json = os.environ.get('GOOGLE_CREDENTIALS')
if not creds_json:
    raise SystemExit("🛑 Error: GOOGLE_CREDENTIALS not found in GitHub Secrets.")
creds_dict = json.loads(creds_json)
scopes = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]
creds = Credentials.from_service_account_info(creds_dict, scopes=scopes)
gc = gspread.authorize(creds)

# ==========================================
# 2. READ UNIFIED MASTER SHEET, MARKETSMITH, & QUARTERLY FUNDAMENTALS
# ==========================================
SINGLE_SHEET_URL = 'https://docs.google.com/spreadsheets/d/1A2fUfXGKXXQxzFnoR30cFVqtmb-28KTi4fR4N0e507g/edit?usp=sharing'
spreadsheet = gc.open_by_url(SINGLE_SHEET_URL)
MASTER_TAB_NAME = "Avg_Rupee_Volume_Master"
TARGET_TAB_NAME = "Daily_Technicals"

MS_COLS = [
    "EPS_Rating", "RS_Rating", "AD_Rating", "Group_Rank", "Composite_Strength",
    "SMR_Strength", "RS_3_Mth", "RS_6_Mth", "Sales_Percentage_Chg_Last_Qtr",
    "Sales_Percentage_Chg_Last_Qtr_-_1_Qtr_Ago", "EPS_Percentage_Chg_Last_Qtr",
    "EPS_Percentage_Chg_Last_Qtr_-_1_Qtr_Ago", "Sales_Percentage_Chg_Last_Yr",
    "EPS_Percentage_Chg_Last_Yr", "EBIT_Margin_Last_Yr", "Pre-Tax_Margin_Last_Yr",
    "After_Tax_Margin_Last_Yr", "ROIC_Last_Yr", "ROE_Last_Yr",
    "LT_Debt__Equity_Last_Yr", "IPO_Date", "Industry_Group",
    "Percentage_from_Pivot_Weekly", "Days_from_Pivot", "Weeks_from_Pivot",
    "Blue_Dot_Count"
]

QF_COLS = ["Curr Qtr OPM %", "OPM YoY Chg (pp)", "OPM QoQ Chg (pp)"]

try:
    master_ws = spreadsheet.worksheet(MASTER_TAB_NAME)
    df_master = pd.DataFrame(master_ws.get_all_records())
    df_master['Symbol'] = df_master['Symbol'].astype(str).str.strip().str.upper()
except Exception as e:
    raise SystemExit(f"🛑 Error: Could not read Master tab. {e}")

try:
    ms_ws = spreadsheet.worksheet("marketsmith database")
    df_ms = pd.DataFrame(ms_ws.get_all_records())
    if 'Symbol' in df_ms.columns:
        df_ms['Symbol'] = df_ms['Symbol'].astype(str).str.strip().str.upper()
        df_ms = df_ms[['Symbol'] + [c for c in MS_COLS if c in df_ms.columns]]
    else:
        df_ms = pd.DataFrame(columns=['Symbol'])
except Exception:
    df_ms = pd.DataFrame(columns=['Symbol'])

try:
    qf_ws = spreadsheet.worksheet("Quarterly_Fundamentals")
    df_qf = pd.DataFrame(qf_ws.get_all_records())
    if 'Symbol' in df_qf.columns:
        df_qf['Symbol'] = df_qf['Symbol'].astype(str).str.strip().str.upper()
        df_qf = df_qf[['Symbol'] + [c for c in QF_COLS if c in df_qf.columns]]
    else:
        df_qf = pd.DataFrame(columns=['Symbol'])
except Exception:
    df_qf = pd.DataFrame(columns=['Symbol'])

tickers = (df_master['Symbol'] + '.NS').tolist()
if '^NSEI' not in tickers:
    tickers.append('^NSEI')

# ==========================================
# 3. BATCH DOWNLOAD (2 YEARS FOR SPEED)
# ==========================================
print(f"Downloading 2 years of price history for {len(tickers)} stocks...", flush=True)
def chunker(seq, size):
    return (seq[pos:pos + size] for pos in range(0, len(seq), size))

ticker_chunks = list(chunker(tickers, 250))
all_chunks = []
for i, chunk in enumerate(ticker_chunks):
    chunk_data = yf.download(chunk, period="2y", group_by="ticker", threads=True, progress=False)
    all_chunks.append(chunk_data)
    time.sleep(2)

data = pd.concat(all_chunks, axis=1)
if not data.empty:
    data.index = pd.to_datetime(data.index).tz_localize(None).normalize()
    data = data.groupby(data.index).max()

# ==========================================
# 4. VECTORIZED RELATIVE STRENGTH RANKING (WEBSTER 3M & CLASSIC 12M)
# ==========================================
print("\nCalculating Cross-Sectional RS Ratings (Webster 3M & Classic 12M)...", flush=True)
close_data = pd.DataFrame()
for t in tickers:
    if t in data.columns.levels[0] and 'Close' in data[t]:
        close_data[t] = data[t]['Close']

nifty = close_data['^NSEI'].ffill() if '^NSEI' in close_data.columns else None
close_data.drop(columns=['^NSEI'], inplace=True, errors='ignore')

if nifty is not None and not close_data.empty:
    rs_line_base = close_data.ffill().div(nifty, axis=0)
    webster_base = rs_line_base.ewm(span=63, adjust=False, min_periods=20).mean()

    # IPO-safe ROC: fallback to earliest available bar for stocks < 1 year old
    first_valid_close = close_data.bfill().iloc[0]
    c_63 = close_data.shift(63).fillna(first_valid_close)
    c_126 = close_data.shift(126).fillna(first_valid_close)
    c_189 = close_data.shift(189).fillna(first_valid_close)
    c_252 = close_data.shift(252).fillna(first_valid_close)

    roc_63 = close_data / c_63
    roc_126 = close_data / c_126
    roc_189 = close_data / c_189
    roc_252 = close_data / c_252
    classic_base = (roc_63 * 2.0) + roc_126 + roc_189 + roc_252

    def calc_1_to_99_rank(row):
        return ((row.rank(pct=True) * 98.0) + 1.0).round(0)

    latest_webster_ranks = calc_1_to_99_rank(webster_base.iloc[-1])
    latest_classic_ranks = calc_1_to_99_rank(classic_base.iloc[-1])

    fridays_idx = close_data.index[close_data.index.dayofweek == 4]
    webster_friday_ranks = webster_base.loc[fridays_idx].apply(calc_1_to_99_rank, axis=1)
    classic_friday_ranks = classic_base.loc[fridays_idx].apply(calc_1_to_99_rank, axis=1)
else:
    latest_webster_ranks = pd.Series(dtype=float)
    latest_classic_ranks = pd.Series(dtype=float)
    webster_friday_ranks = pd.DataFrame()
    classic_friday_ranks = pd.DataFrame()

# ==========================================
# 5. TECH METRICS & CHART GENERATION (SMART IPO ATH/ATL LOGIC)
# ==========================================
print("\nGenerating Sheet Analytics & Custom Visual Chart PNGs...", flush=True)
tech_metrics = {}
plt.style.use('dark_background')
plt.rcParams.update({
    'figure.facecolor': '#131722', 'axes.facecolor': '#131722',
    'axes.edgecolor': '#2a2e39', 'grid.color': '#2a2e39',
    'xtick.color': '#8a93a6', 'ytick.color': '#8a93a6', 'font.size': 8
})

IPO_MIN_COOLING_DAYS = 20

for ticker in tickers:
    if ticker == '^NSEI':
        continue
    stock_sym = ticker.replace('.NS', '')
    try:
        df = data[ticker].copy().dropna(subset=['Close']) if len(tickers) > 1 else data.copy().dropna(subset=['Close'])
        if len(df) < 5:
            continue

        d_bars = len(df)
        is_ipo_cooled = d_bars >= IPO_MIN_COOLING_DAYS
        lookback_52w = min(252, d_bars)

        close = df['Close'].iloc[-1]
        high_52w = df['High'].tail(lookback_52w).max()
        safe_low_series = df['Low'].replace(0, np.nan)
        low_52w = safe_low_series.tail(lookback_52w).min()

        df['tr1'] = df['High'] - df['Low']
        df['tr2'] = abs(df['High'] - df['Close'].shift(1))
        df['tr3'] = abs(df['Low'] - df['Close'].shift(1))
        atr_14 = df[['tr1', 'tr2', 'tr3']].max(axis=1).rolling(14, min_periods=1).mean().iloc[-1]

        df['Safe_Low'] = safe_low_series
        adr_20 = ((df['High'] / df['Safe_Low']) - 1).replace([np.inf, -np.inf], np.nan).rolling(window=20, min_periods=5).mean().iloc[-1] * 100

        # 20-Day Kaufman Efficiency Ratio (0 to 1)
        if d_bars >= 21:
            er_dir = abs(df['Close'].iloc[-1] - df['Close'].iloc[-21])
            er_vol = df['Close'].diff().abs().tail(20).sum()
            er_20 = (er_dir / er_vol) if (pd.notna(er_vol) and er_vol > 0) else 0.0
        else:
            er_20 = np.nan

        avg_vol_20 = df['Volume'].rolling(window=20, min_periods=1).mean().iloc[-1]
        rvol_20 = (df['Volume'].iloc[-1] / avg_vol_20) if avg_vol_20 > 0 else np.nan
        daily_down_vols = df['Volume'].where(df['Close'] < df['Close'].shift(1), 0)
        max_down_vol_10d = daily_down_vols.shift(1).rolling(10, min_periods=1).max()
        ppv_10d_count = ((df['Close'] > df['Close'].shift(1)) & (df['Volume'] > max_down_vol_10d)).tail(10).sum()

        df['ema4'] = df['Close'].ewm(span=4, adjust=False, min_periods=1).mean()
        df['ema6'] = df['Close'].ewm(span=6, adjust=False, min_periods=1).mean()
        df['ema9'] = df['Close'].ewm(span=9, adjust=False, min_periods=1).mean()
        df['ema21'] = df['Close'].ewm(span=21, adjust=False, min_periods=1).mean()
        df['ema50'] = df['Close'].ewm(span=50, adjust=False, min_periods=1).mean()

        weekly_df = df.resample('W-FRI').agg({
            'Open': 'first', 'High': 'max', 'Low': 'min', 'Close': 'last', 'Volume': 'sum'
        }).dropna()

        if len(weekly_df) >= 4:
            wk_sma_4 = weekly_df['Close'].rolling(4, min_periods=2).mean().iloc[-1]
            wk_sma_10 = weekly_df['Close'].rolling(10, min_periods=2).mean().iloc[-1]
            weekly_down_vols = weekly_df['Volume'].where(weekly_df['Close'] < weekly_df['Close'].shift(1), 0)
            max_down_vol_10w = weekly_down_vols.shift(1).rolling(10, min_periods=1).max()
            ppv_4w_count = ((weekly_df['Close'] > weekly_df['Close'].shift(1)) & (weekly_df['Volume'] > max_down_vol_10w)).tail(4).sum()
        else:
            wk_sma_4 = wk_sma_10 = np.nan
            ppv_4w_count = 0

        dist_4 = (close - df['ema4'].iloc[-1]) / atr_14 if pd.notna(atr_14) and atr_14 != 0 else np.nan
        dist_6 = (close - df['ema6'].iloc[-1]) / atr_14 if pd.notna(atr_14) and atr_14 != 0 else np.nan
        dist_9 = (close - df['ema9'].iloc[-1]) / atr_14 if pd.notna(atr_14) and atr_14 != 0 else np.nan
        dist_21 = (close - df['ema21'].iloc[-1]) / atr_14 if pd.notna(atr_14) and atr_14 != 0 else np.nan
        dist_50 = (close - df['ema50'].iloc[-1]) / atr_14 if pd.notna(atr_14) and atr_14 != 0 else np.nan
        dist_w4 = (close - wk_sma_4) / atr_14 if pd.notna(atr_14) and atr_14 != 0 else np.nan
        dist_w10 = (close - wk_sma_10) / atr_14 if pd.notna(atr_14) and atr_14 != 0 else np.nan

        # Daily Support Gap (Daily 14-ATR)
        c_vals = df['Close'].values
        l_vals = df['Low'].values
        active_gaps = []
        for j in range(1, len(c_vals)):
            if l_vals[j] > c_vals[j - 1]:
                active_gaps.append([l_vals[j], c_vals[j - 1]])
            for k in range(len(active_gaps) - 1, -1, -1):
                if c_vals[j] < active_gaps[k][0]:
                    if c_vals[j] <= active_gaps[k][1]:
                        active_gaps.pop(k)
                    else:
                        active_gaps[k][0] = c_vals[j]
            if len(active_gaps) > 20:
                active_gaps.pop(0)

        nearest_sg_top = np.nan
        if active_gaps:
            min_diff = float('inf')
            for gap in active_gaps:
                diff = close - gap[0]
                if 0 <= diff < min_diff:
                    min_diff = diff
                    nearest_sg_top = gap[0]
        dist_sg = (close - nearest_sg_top) / atr_14 if pd.notna(atr_14) and atr_14 != 0 and pd.notna(nearest_sg_top) else np.nan

        # Weekly Support Gap (Weekly 14-ATR)
        wc_vals = weekly_df['Close'].values
        wl_vals = weekly_df['Low'].values
        w_active_gaps = []
        for j in range(1, len(wc_vals)):
            if wl_vals[j] > wc_vals[j - 1]:
                w_active_gaps.append([wl_vals[j], wc_vals[j - 1]])
            for k in range(len(w_active_gaps) - 1, -1, -1):
                if wc_vals[j] < w_active_gaps[k][0]:
                    if wc_vals[j] <= w_active_gaps[k][1]:
                        w_active_gaps.pop(k)
                    else:
                        w_active_gaps[k][0] = wc_vals[j]
            if len(w_active_gaps) > 20:
                w_active_gaps.pop(0)

        nearest_wsg_top = np.nan
        if w_active_gaps:
            min_diff = float('inf')
            for gap in w_active_gaps:
                diff = close - gap[0]
                if 0 <= diff < min_diff:
                    min_diff = diff
                    nearest_wsg_top = gap[0]

        w_tr1 = weekly_df['High'] - weekly_df['Low']
        w_tr2 = (weekly_df['High'] - weekly_df['Close'].shift(1)).abs()
        w_tr3 = (weekly_df['Low'] - weekly_df['Close'].shift(1)).abs()
        w_atr_14 = pd.concat([w_tr1, w_tr2, w_tr3], axis=1).max(axis=1).rolling(14, min_periods=1).mean().iloc[-1] if not weekly_df.empty else np.nan
        dist_wsg = (close - nearest_wsg_top) / w_atr_14 if pd.notna(w_atr_14) and w_atr_14 != 0 and pd.notna(nearest_wsg_top) else np.nan

        ret_1d = df['Close'].pct_change(periods=1).iloc[-1] * 100 if d_bars >= 2 else np.nan
        ret_1w = df['Close'].pct_change(periods=5).iloc[-1] * 100 if d_bars >= 6 else np.nan
        if len(weekly_df) >= 2:
            ret_curr_wk_body = ((weekly_df['Close'].iloc[-1] / weekly_df['Open'].iloc[-1]) - 1) * 100
            ret_prev_wk_body = ((weekly_df['Close'].iloc[-2] / weekly_df['Open'].iloc[-2]) - 1) * 100
        else:
            ret_curr_wk_body = ret_prev_wk_body = np.nan

        ret_1m = df['Close'].pct_change(periods=21).iloc[-1] * 100 if d_bars >= 22 else np.nan
        ret_3m = df['Close'].pct_change(periods=63).iloc[-1] * 100 if d_bars >= 64 else np.nan
        ret_6m = df['Close'].pct_change(periods=126).iloc[-1] * 100 if d_bars >= 127 else np.nan
        dist_ema21 = ((close - df['ema21'].iloc[-1]) / df['ema21'].iloc[-1]) * 100

        # Approach 2 Smart IPO ATH/ATL Logic (matches TradingView v4.2)
        dist_high = ((close - high_52w) / high_52w) * 100 if (is_ipo_cooled and pd.notna(high_52w) and high_52w > 0) else np.nan
        dist_low = ((close - low_52w) / low_52w) * 100 if (is_ipo_cooled and pd.notna(low_52w) and low_52w > 0) else np.nan
        ret_past_2m_till_last_month = ((df['Close'].iloc[-22] / df['Close'].iloc[-64]) - 1) * 100 if d_bars >= 64 else np.nan

        if '^NSEI' in data.columns.levels[0]:
            aligned_nifty = data['^NSEI']['Close'].reindex(df.index).ffill()
            df['RS_Line'] = df['Close'] / aligned_nifty
            df['RS_21_EMA'] = df['RS_Line'].ewm(span=21, adjust=False, min_periods=1).mean()
            rs_52w_high = df['RS_Line'].tail(lookback_52w).max()

            current_rs = df['RS_Line'].iloc[-1]
            current_rs_21ema = df['RS_21_EMA'].iloc[-1]

            rs_off_high = ((current_rs - rs_52w_high) / rs_52w_high) * 100 if (is_ipo_cooled and pd.notna(rs_52w_high) and rs_52w_high > 0) else np.nan
            dist_rs_21ema = ((current_rs - current_rs_21ema) / current_rs_21ema) * 100 if pd.notna(current_rs_21ema) else np.nan
            rs_1w_chg = df['RS_Line'].pct_change(periods=5, fill_method=None).iloc[-1] * 100 if d_bars >= 6 else np.nan

            is_out = (df['Close'].pct_change(fill_method=None) > aligned_nifty.pct_change(fill_method=None)).astype(int)
            len_10, len_20, len_50 = float(len(is_out.tail(10))), float(len(is_out.tail(20))), float(len(is_out.tail(50)))

            rs_10d_outperf = round((is_out.tail(10).sum() / len_10) * 100) if len_10 > 0 else np.nan
            rs_20d_outperf = round((is_out.tail(20).sum() / len_20) * 100) if len_20 > 0 else np.nan
            rs_50d_outperf = round((is_out.tail(50).sum() / len_50) * 100) if len_50 > 0 else np.nan
        else:
            rs_off_high = dist_rs_21ema = rs_1w_chg = rs_10d_outperf = rs_20d_outperf = rs_50d_outperf = np.nan

        w_rank = latest_webster_ranks.get(ticker, np.nan)
        c_rank = latest_classic_ranks.get(ticker, np.nan)

        tech_metrics[stock_sym] = {
            "Close": round(close, 2) if pd.notna(close) else "",
            "Efficiency_20D": round(er_20, 4) if pd.notna(er_20) else "",
            "Webster 3M RS": int(w_rank) if pd.notna(w_rank) else "",
            "Classic 12M RS": int(c_rank) if pd.notna(c_rank) else "",
            "RS Line % off 52W High": round(rs_off_high, 2) if pd.notna(rs_off_high) else "",
            "% Dist from RS 21 EMA": round(dist_rs_21ema, 2) if pd.notna(dist_rs_21ema) else "",
            "RS Line 1W Change %": round(rs_1w_chg, 2) if pd.notna(rs_1w_chg) else "",
            "RS Outperform (10D) %": int(rs_10d_outperf) if pd.notna(rs_10d_outperf) else "",
            "RS Outperform (20D) %": int(rs_20d_outperf) if pd.notna(rs_20d_outperf) else "",
            "RS Outperform (50D) %": int(rs_50d_outperf) if pd.notna(rs_50d_outperf) else "",
            "ADR %": round(adr_20, 2) if pd.notna(adr_20) else "",
            "RVOL (20D)": round(rvol_20, 2) if pd.notna(rvol_20) else "",
            "PPV (10D)": int(ppv_10d_count) if pd.notna(ppv_10d_count) else 0,
            "PPV (4W)": int(ppv_4w_count) if pd.notna(ppv_4w_count) else 0,
            "1 Day Return %": round(ret_1d, 2) if pd.notna(ret_1d) else "",
            "1 Week Return %": round(ret_1w, 2) if pd.notna(ret_1w) else "",
            "Curr Wk Body %": round(ret_curr_wk_body, 2) if pd.notna(ret_curr_wk_body) else "",
            "Prev Wk Body %": round(ret_prev_wk_body, 2) if pd.notna(ret_prev_wk_body) else "",
            "1 Month Return %": round(ret_1m, 2) if pd.notna(ret_1m) else "",
            "Prev 2M Return (Ending 1M Ago) %": round(ret_past_2m_till_last_month, 2) if pd.notna(ret_past_2m_till_last_month) else "",
            "3 Month Return %": round(ret_3m, 2) if pd.notna(ret_3m) else "",
            "6 Month Return %": round(ret_6m, 2) if pd.notna(ret_6m) else "",
            "% Dist from 21 EMA": round(dist_ema21, 2) if pd.notna(dist_ema21) else "",
            "% above 52W Low": round(dist_low, 2) if pd.notna(dist_low) else "",
            "% off 52W High": round(dist_high, 2) if pd.notna(dist_high) else "",
            "4 EMA": round(df['ema4'].iloc[-1], 2) if pd.notna(df['ema4'].iloc[-1]) else "",
            "6 EMA": round(df['ema6'].iloc[-1], 2) if pd.notna(df['ema6'].iloc[-1]) else "",
            "9 EMA": round(df['ema9'].iloc[-1], 2) if pd.notna(df['ema9'].iloc[-1]) else "",
            "21 EMA": round(df['ema21'].iloc[-1], 2) if pd.notna(df['ema21'].iloc[-1]) else "",
            "50 EMA": round(df['ema50'].iloc[-1], 2) if pd.notna(df['ema50'].iloc[-1]) else "",
            "4 EMA (ATR)": round(dist_4, 2) if pd.notna(dist_4) else "",
            "6 EMA (ATR)": round(dist_6, 2) if pd.notna(dist_6) else "",
            "9 EMA (ATR)": round(dist_9, 2) if pd.notna(dist_9) else "",
            "21 EMA (ATR)": round(dist_21, 2) if pd.notna(dist_21) else "",
            "50 EMA (ATR)": round(dist_50, 2) if pd.notna(dist_50) else "",
            "4W SMA (ATR)": round(dist_w4, 2) if pd.notna(dist_w4) else "",
            "10W SMA (ATR)": round(dist_w10, 2) if pd.notna(dist_w10) else "",
            "Supp Gap (ATR)": round(dist_sg, 2) if pd.notna(dist_sg) else "",
            "Wk Supp Gap (ATR)": round(dist_wsg, 2) if pd.notna(dist_wsg) else ""
        }

        # STATIC CHART GEN
        df_chart = df.tail(65)
        fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(4, 2.5), gridspec_kw={'height_ratios': [3, 1]})
        fig.subplots_adjust(left=0.12, right=0.95, top=0.9, bottom=0.1, hspace=0.05)
        idx = np.arange(len(df_chart))
        up = df_chart['Close'] >= df_chart['Open']
        down = ~up
        ax1.vlines(idx[up], df_chart['Low'][up], df_chart['High'][up], color='#26a69a', linewidth=1)
        ax1.vlines(idx[down], df_chart['Low'][down], df_chart['High'][down], color='#ef5350', linewidth=1)
        ax1.bar(idx[up], df_chart['Close'][up] - df_chart['Open'][up], bottom=df_chart['Open'][up], color='#26a69a', width=0.6)
        ax1.bar(idx[down], df_chart['Open'][down] - df_chart['Close'][down], bottom=df_chart['Close'][down], color='#ef5350', width=0.6)
        ax1.plot(idx, df_chart['ema4'], color='#87CEFA', linewidth=0.8, label='4 EMA')
        ax1.plot(idx, df_chart['ema9'], color='#800080', linewidth=0.8, label='9 EMA')
        ax1.plot(idx, df_chart['ema21'], color='#CC9900', linewidth=0.8, label='21 EMA')
        ax1.plot(idx, df_chart['ema50'], color='#FF0000', linewidth=0.8, label='50 EMA')
        ax1.set_title(f"{stock_sym}", color='white', fontsize=10, fontweight='bold', loc='left', pad=2)
        ax1.grid(True, alpha=0.2)
        ax1.set_xticklabels([])
        ax2.bar(idx[up], df_chart['Volume'][up], color='#26a69a', alpha=0.4, width=0.6)
        ax2.bar(idx[down], df_chart['Volume'][down], color='#ef5350', alpha=0.4, width=0.6)
        ax2.grid(True, alpha=0.2)
        ax2.set_yticklabels([])
        step = max(1, len(df_chart) // 3)
        ax2.set_xticks(idx[::step])
        ax2.set_xticklabels(df_chart.index.strftime('%b %d')[::step], rotation=0)
        plt.savefig(f"charts/{stock_sym}.png", dpi=120, facecolor=fig.get_facecolor(), edgecolor='none')
        plt.close(fig)
    except Exception as e:
        print(f"Error processing {stock_sym}: {e}", flush=True)
        continue

# ==========================================
# 6. GENERATE INDEX CHARTS FOR BREADTH VIEW
# ==========================================
print("\nGenerating Nifty 50 and Smallcap Index Charts...", flush=True)
try:
    idx_data = yf.download(['^NSEI', '^CRSLDX'], period="1y", group_by="ticker", progress=False)
    for idx_sym, file_name in [('^NSEI', 'NIFTY50'), ('^CRSLDX', 'SMALLCAP250')]:
        if idx_sym in idx_data.columns.levels[0]:
            df_idx = idx_data[idx_sym].dropna(subset=['Close']).tail(65)
            fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(4, 2.5), gridspec_kw={'height_ratios': [3, 1]})
            fig.subplots_adjust(left=0.12, right=0.95, top=0.9, bottom=0.1, hspace=0.05)
            idx = np.arange(len(df_idx))
            up = df_idx['Close'] >= df_idx['Open']
            down = ~up
            ax1.vlines(idx[up], df_idx['Low'][up], df_idx['High'][up], color='#26a69a', linewidth=1)
            ax1.vlines(idx[down], df_idx['Low'][down], df_idx['High'][down], color='#ef5350', linewidth=1)
            ax1.bar(idx[up], df_idx['Close'][up] - df_idx['Open'][up], bottom=df_idx['Open'][up], color='#26a69a', width=0.6)
            ax1.bar(idx[down], df_idx['Open'][down] - df_idx['Close'][down], bottom=df_idx['Close'][down], color='#ef5350', width=0.6)
            ax1.set_title(file_name, color='white', fontsize=10, fontweight='bold', loc='left', pad=2)
            ax1.grid(True, alpha=0.2)
            ax1.set_xticklabels([])
            if 'Volume' in df_idx.columns and df_idx['Volume'].sum() > 0:
                ax2.bar(idx[up], df_idx['Volume'][up], color='#26a69a', alpha=0.4, width=0.6)
                ax2.bar(idx[down], df_idx['Volume'][down], color='#ef5350', alpha=0.4, width=0.6)
            ax2.grid(True, alpha=0.2)
            ax2.set_yticklabels([])
            step = max(1, len(df_idx) // 3)
            ax2.set_xticks(idx[::step])
            ax2.set_xticklabels(df_idx.index.strftime('%b %d')[::step], rotation=0)
            plt.savefig(f"charts/{file_name}.png", dpi=120, facecolor=fig.get_facecolor(), edgecolor='none')
            plt.close(fig)
except Exception as e:
    print(f"Error generating index charts: {e}", flush=True)

# ==========================================
# 7. PUSH IMAGES TO PUBLIC GITHUB REPO
# ==========================================
print("\nPushing generated charts to public CDN repository...", flush=True)
GITHUB_USER = "abhinavbhuvns-creator"
PUBLIC_REPO = "alpha-charts"
GH_PAT = os.environ.get('GH_PAT')
if GH_PAT:
    try:
        repo_url = f"https://{GH_PAT}@github.com/{GITHUB_USER}/{PUBLIC_REPO}.git"
        os.system(f"git clone {repo_url}")
        for file in os.listdir("charts"):
            shutil.copy(os.path.join("charts", file), os.path.join(PUBLIC_REPO, file))
        os.chdir(PUBLIC_REPO)
        os.system("git config user.name 'github-actions[bot]'")
        os.system("git config user.email 'github-actions[bot]@users.noreply.github.com'")
        os.system("git add .")
        os.system("git commit -m 'Auto-update daily static charts'")
        os.system("git push")
        os.chdir("..")
        print("✅ Charts successfully synced to public CDN!", flush=True)
    except Exception as e:
        print(f"⚠️ Error pushing charts: {e}", flush=True)
else:
    print("⚠️ GH_PAT secret not found. Skipping chart push to public repo.", flush=True)

# ==========================================
# 8. MERGE DATA & WRITE TO GOOGLE SHEET
# ==========================================
print("Updating Google Sheets Master Framework...", flush=True)
df_tech = pd.DataFrame.from_dict(tech_metrics, orient='index').reset_index()
df_tech.rename(columns={'index': 'Symbol'}, inplace=True)
df_final = pd.merge(df_master, df_tech, on='Symbol', how='left').fillna("")

if not df_ms.empty:
    df_final = pd.merge(df_final, df_ms, on='Symbol', how='left')
    for col in [c for c in df_ms.columns if c != 'Symbol']:
        df_final[col] = df_final[col].replace(r'^\s*$', np.nan, regex=True).fillna("N/A")

if not df_qf.empty:
    df_final = pd.merge(df_final, df_qf, on='Symbol', how='left')
    for col in [c for c in df_qf.columns if c != 'Symbol']:
        df_final[col] = df_final[col].replace(r'^\s*$', np.nan, regex=True).fillna("N/A")

df_final = df_final.replace([np.inf, -np.inf], np.nan).fillna("")
try:
    target_ws = spreadsheet.worksheet(TARGET_TAB_NAME)
    target_ws.clear()
except Exception:
    target_ws = spreadsheet.add_worksheet(title=TARGET_TAB_NAME, rows="2500", cols="85")

sheet_output = [df_final.columns.values.tolist()] + df_final.values.tolist()
target_ws.update(values=sheet_output, range_name='A1', value_input_option='USER_ENTERED')
target_ws.freeze(rows=1)
target_ws.format('A1:Z1', {'textFormat': {'bold': True}, "backgroundColor": {"red": 0.9, "green": 0.9, "blue": 0.9}})

if not webster_friday_ranks.empty and not classic_friday_ranks.empty:
    recent_fridays = fridays_idx[-26:]
    webster_hist = webster_friday_ranks.loc[recent_fridays].round(0).fillna("")
    classic_hist = classic_friday_ranks.loc[recent_fridays].round(0).fillna("")

    webster_hist.columns = [c.replace('.NS', '') for c in webster_hist.columns]
    webster_hist.index = webster_hist.index.strftime('%Y-%m-%d')
    webster_hist = webster_hist.reset_index().rename(columns={'Date': 'Friday_Date'}).replace([np.inf, -np.inf], np.nan).fillna("")

    classic_hist.columns = [c.replace('.NS', '') for c in classic_hist.columns]
    classic_hist.index = classic_hist.index.strftime('%Y-%m-%d')
    classic_hist = classic_hist.reset_index().rename(columns={'Date': 'Friday_Date'}).replace([np.inf, -np.inf], np.nan).fillna("")

    try:
        w_ws = spreadsheet.worksheet("Webster_3M_History")
        w_ws.clear()
    except Exception:
        w_ws = spreadsheet.add_worksheet(title="Webster_3M_History", rows="100", cols="2100")
    w_ws.update(values=[webster_hist.columns.values.tolist()] + webster_hist.values.tolist(), range_name='A1')
    w_ws.freeze(rows=1, cols=1)

    try:
        c_ws = spreadsheet.worksheet("Classic_12M_History")
        c_ws.clear()
    except Exception:
        c_ws = spreadsheet.add_worksheet(title="Classic_12M_History", rows="100", cols="2100")
    c_ws.update(values=[classic_hist.columns.values.tolist()] + classic_hist.values.tolist(), range_name='A1')
    c_ws.freeze(rows=1, cols=1)

# ==========================================
# 9. MARKET BREADTH (DAILY APPEND LOGIC)
# ==========================================
print("\nUpdating Market Breadth History (Daily Append)...", flush=True)
try:
    try:
        breadth_ws = spreadsheet.worksheet("Market_Breadth_History")
        existing_breadth_data = breadth_ws.get_all_records()
        df_existing_breadth = pd.DataFrame(existing_breadth_data)
    except Exception:
        df_existing_breadth = pd.DataFrame()

    valid_tickers = [t for t in tickers if t in data.columns.levels[0] and t != '^NSEI']
    close_df = pd.DataFrame({t: data[t]['Close'] for t in valid_tickers})
    vol_df = pd.DataFrame({t: data[t]['Volume'] for t in valid_tickers})
    high_df = pd.DataFrame({t: data[t]['High'] for t in valid_tickers})
    low_df = pd.DataFrame({t: data[t]['Low'] for t in valid_tickers})

    prev_close = close_df.shift(1)
    up_counts = (close_df > prev_close).sum(axis=1)
    down_counts = (close_df < prev_close).sum(axis=1)
    rolling_up_5 = up_counts.rolling(5).sum()
    rolling_down_5 = down_counts.rolling(5).sum()
    ratio_5d = round(rolling_up_5 / rolling_down_5.replace(0, np.nan), 2)

    ema9_df_b = close_df.ewm(span=9, adjust=False, min_periods=1).mean()
    ema21_df_b = close_df.ewm(span=21, adjust=False, min_periods=1).mean()
    above_9 = (close_df > ema9_df_b).sum(axis=1)
    below_9 = (close_df < ema9_df_b).sum(axis=1)
    above_21 = (close_df > ema21_df_b).sum(axis=1)
    below_21 = (close_df < ema21_df_b).sum(axis=1)

    sma50 = close_df.rolling(50, min_periods=1).mean()
    sma200 = close_df.rolling(200, min_periods=1).mean()
    above_50 = (close_df > sma50).sum(axis=1)
    below_50 = (close_df < sma50).sum(axis=1)
    above_200 = (close_df > sma200).sum(axis=1)
    below_200 = (close_df < sma200).sum(axis=1)

    high252 = high_df.rolling(252, min_periods=20).max()
    low252 = low_df.rolling(252, min_periods=20).min()
    new_highs = (high_df >= high252).sum(axis=1)
    new_lows = (low_df <= low252).sum(axis=1)

    avg_vol_50 = vol_df.rolling(50, min_periods=1).mean()
    up_on_vol = ((close_df.pct_change() >= 0.045) & (vol_df > 2 * avg_vol_50) & (close_df > 40)).sum(axis=1)

    prev_max_252 = prev_close.rolling(252, min_periods=20).max()
    high_52w_scan = ((close_df > prev_max_252) & (close_df > 40)).sum(axis=1)

    breadth_recent_df = pd.DataFrame({
        'Date': close_df.index.strftime('%Y-%m-%d'),
        'Stock Up': up_counts,
        'Stock Down': down_counts,
        '5 Day Ratio': ratio_5d,
        'New High': new_highs,
        'New Low': new_lows,
        'Above 9 EMA': above_9,
        'Below 9 EMA': below_9,
        'Above 21 EMA': above_21,
        'Below 21 EMA': below_21,
        'Above 50 SMA': above_50,
        'Below 50 SMA': below_50,
        'Above 200 SMA': above_200,
        'Below 200 SMA': below_200,
        'Up on Volume': up_on_vol,
        '52 Week High': high_52w_scan
    }).dropna().tail(5)

    if not df_existing_breadth.empty and 'Watchlist One Day' in df_existing_breadth.columns:
        df_existing_breadth.drop(columns=['Watchlist One Day'], inplace=True, errors='ignore')

    combined_breadth = pd.concat([breadth_recent_df, df_existing_breadth])
    combined_breadth = combined_breadth.drop_duplicates(subset=['Date'], keep='first')
    combined_breadth = combined_breadth.sort_values('Date', ascending=False).head(1260)
    combined_breadth = combined_breadth.replace([np.inf, -np.inf], np.nan).fillna("")

    try:
        breadth_ws.clear()
    except Exception:
        breadth_ws = spreadsheet.add_worksheet(title="Market_Breadth_History", rows="1500", cols="20")

    breadth_out = [combined_breadth.columns.values.tolist()] + combined_breadth.values.tolist()
    breadth_ws.update(values=breadth_out, range_name='A1', value_input_option='USER_ENTERED')
    breadth_ws.format('A1:P1', {'textFormat': {'bold': True}, "backgroundColor": {"red": 0.9, "green": 0.9, "blue": 0.9}})
    print(" -> Successfully appended daily breadth data.", flush=True)
except Exception as e:
    print(f" -> Could not calculate market breadth: {e}", flush=True)

# ==========================================
# 10. BUILD SYNTHETIC ETF CHARTS (GROWTH50)
# ==========================================
print("\nBuilding Synthetic Equal-Weight ETF for GROWTH50...", flush=True)
try:
    ws_growth = spreadsheet.worksheet("GROWTH50")
    df_etf_stocks = pd.DataFrame(ws_growth.get_all_records())
    sym_col = next((c for c in df_etf_stocks.columns if 'symbol' in c.lower() or 'ticker' in c.lower()), None)
    if sym_col:
        etf_tickers = (df_etf_stocks[sym_col].astype(str).str.strip().str.upper() + '.NS').tolist()
        valid_tickers = [t for t in etf_tickers if t in data.columns.levels[0] and t != '^NSEI']

        if valid_tickers:
            df_hist = data[valid_tickers].tail(252).ffill().bfill()
            index_open = pd.Series(0.0, index=df_hist.index)
            index_high = pd.Series(0.0, index=df_hist.index)
            index_low = pd.Series(0.0, index=df_hist.index)
            index_close = pd.Series(0.0, index=df_hist.index)

            valid_count = 0
            for t in valid_tickers:
                c_series = df_hist[t]['Close']
                if c_series.empty or pd.isna(c_series.iloc[0]) or c_series.iloc[0] == 0:
                    continue
                factor = 100.0 / c_series.iloc[0]
                index_open += df_hist[t]['Open'] * factor
                index_high += df_hist[t]['High'] * factor
                index_low += df_hist[t]['Low'] * factor
                index_close += df_hist[t]['Close'] * factor
                valid_count += 1

            if valid_count > 0:
                df_index = pd.DataFrame({
                    'Open': round(index_open / valid_count, 2),
                    'High': round(index_high / valid_count, 2),
                    'Low': round(index_low / valid_count, 2),
                    'Close': round(index_close / valid_count, 2)
                })

                df_index['9 EMA'] = round(df_index['Close'].ewm(span=9, adjust=False).mean(), 2)
                df_index['21 EMA'] = round(df_index['Close'].ewm(span=21, adjust=False).mean(), 2)
                df_index['50 EMA'] = round(df_index['Close'].ewm(span=50, adjust=False).mean(), 2)

                df_idx_chart = df_index.tail(65).copy()
                fig, ax1 = plt.subplots(1, 1, figsize=(4, 2.5))
                fig.subplots_adjust(left=0.12, right=0.95, top=0.9, bottom=0.15)
                idx = np.arange(len(df_idx_chart))
                up = df_idx_chart['Close'] >= df_idx_chart['Open']
                down = ~up
                ax1.vlines(idx[up], df_idx_chart['Low'][up], df_idx_chart['High'][up], color='#26a69a', linewidth=1)
                ax1.vlines(idx[down], df_idx_chart['Low'][down], df_idx_chart['High'][down], color='#ef5350', linewidth=1)
                ax1.bar(idx[up], df_idx_chart['Close'][up] - df_idx_chart['Open'][up], bottom=df_idx_chart['Open'][up], color='#26a69a', width=0.6)
                ax1.bar(idx[down], df_idx_chart['Open'][down] - df_idx_chart['Close'][down], bottom=df_idx_chart['Close'][down], color='#ef5350', width=0.6)

                ax1.plot(idx, df_idx_chart['9 EMA'], color='#87CEFA', linewidth=0.8, label='9 EMA')
                ax1.plot(idx, df_idx_chart['21 EMA'], color='#26a69a', linewidth=0.8, label='21 EMA')
                ax1.plot(idx, df_idx_chart['50 EMA'], color='#f5b041', linewidth=0.8, label='50 EMA')
                ax1.set_title("GROWTH50 Index", color='white', fontsize=10, fontweight='bold', loc='left', pad=2)
                ax1.grid(True, alpha=0.2)
                step = max(1, len(df_idx_chart) // 3)
                ax1.set_xticks(idx[::step])
                df_idx_chart = df_idx_chart.reset_index()
                ax1.set_xticklabels(pd.to_datetime(df_idx_chart['Date']).dt.strftime('%b %d')[::step], rotation=0)
                plt.savefig("charts/Chart_GROWTH50.png", dpi=120, facecolor=fig.get_facecolor(), edgecolor='none')
                plt.close(fig)

                df_index.reset_index(inplace=True)
                df_index['Date'] = df_index['Date'].dt.strftime('%Y-%m-%d')
                try:
                    out_ws = spreadsheet.worksheet("Chart_GROWTH50")
                    out_ws.clear()
                except Exception:
                    out_ws = spreadsheet.add_worksheet(title="Chart_GROWTH50", rows="300", cols="10")

                df_index = df_index.replace([np.inf, -np.inf], np.nan).fillna("")
                out_data = [df_index.columns.values.tolist()] + df_index.values.tolist()
                out_ws.update(values=out_data, range_name='A1')
except Exception as e:
    print(f" -> Could not build ETF chart: {e}", flush=True)

# ==========================================
# 11. LIQUID LEADERS ENGINE (RANKING, THEME HEAT & 9/21/50 EMA TREND)
# ==========================================
print("\nBuilding NSE Liquid Leaders, Theme Heat & 9/21/50 EMA Trend tabs...", flush=True)
try:
    LL_MIN_PRICE = 50.0
    LL_MIN_ADR = 3.0
    LL_POOL_SIZE = 100

    market_close_date = close_data.index.max().strftime('%Y-%m-%d') if not close_data.empty else pd.Timestamp.today().strftime('%Y-%m-%d')

    df_ll_base = df_final.copy()
    df_ll_base['_vol_cr'] = pd.to_numeric(df_ll_base.get('Avg_Rupee_Volume_Crores', 0).astype(str).str.replace(',', '', regex=False), errors='coerce')
    df_ll_base['_close'] = pd.to_numeric(df_ll_base.get('Close', np.nan), errors='coerce')
    df_ll_base['_adr'] = pd.to_numeric(df_ll_base.get('ADR %', np.nan), errors='coerce')
    df_ll_base['_r1d'] = pd.to_numeric(df_ll_base.get('1 Day Return %', np.nan), errors='coerce')
    df_ll_base['_r1w'] = pd.to_numeric(df_ll_base.get('1 Week Return %', np.nan), errors='coerce')
    df_ll_base['_r1m'] = pd.to_numeric(df_ll_base.get('1 Month Return %', np.nan), errors='coerce')
    df_ll_base['_w3m'] = pd.to_numeric(df_ll_base.get('Webster 3M RS', np.nan), errors='coerce')
    df_ll_base['_c12m'] = pd.to_numeric(df_ll_base.get('Classic 12M RS', np.nan), errors='coerce')
    df_ll_base['_rs20'] = pd.to_numeric(df_ll_base.get('RS Outperform (20D) %', np.nan), errors='coerce')
    df_ll_base['_er20'] = pd.to_numeric(df_ll_base.get('Efficiency_20D', np.nan), errors='coerce')
    df_ll_base['_ema9'] = pd.to_numeric(df_ll_base.get('9 EMA', np.nan), errors='coerce')
    df_ll_base['_ema21'] = pd.to_numeric(df_ll_base.get('21 EMA', np.nan), errors='coerce')
    df_ll_base['_ema50'] = pd.to_numeric(df_ll_base.get('50 EMA', np.nan), errors='coerce')

    # Clean Theme label from Industry Group
    if 'Industry Group' in df_ll_base.columns:
        df_ll_base['_theme'] = df_ll_base['Industry Group'].astype(str).str.strip()
    elif 'Industry_Group' in df_ll_base.columns:
        df_ll_base['_theme'] = df_ll_base['Industry_Group'].astype(str).str.strip()
    else:
        df_ll_base['_theme'] = "Unclassified"
    df_ll_base.loc[df_ll_base['_theme'].isin(['', 'nan', 'None', 'N/A']), '_theme'] = "Unclassified"

    # Top 100 Liquid High-ADR Pool
    pool_mask = (df_ll_base['_close'] >= LL_MIN_PRICE) & (df_ll_base['_adr'] >= LL_MIN_ADR) & (df_ll_base['_vol_cr'] > 0)
    df_ll = df_ll_base[pool_mask].sort_values('_vol_cr', ascending=False).head(LL_POOL_SIZE).copy()

    if not df_ll.empty:
        def pct_0_1(series):
            n = len(series)
            if n <= 1:
                return pd.Series(1.0, index=series.index)
            return (series.rank(method='average') - 1.0) / (n - 1.0)

        # --- 11A. THEME HEAT (0-100: Turnover /45 + Breadth /25 + Momentum /30) ---
        theme_rows = []
        for theme_name, grp in df_ll.groupby('_theme'):
            cnt = len(grp)
            adv_cnt = int((grp['_r1w'] > 0).sum())
            theme_rows.append({
                'Theme': theme_name,
                'Stock_Count': cnt,
                'Total_Vol_Cr': grp['_vol_cr'].sum(),
                'Ret_1D': grp['_r1d'].mean(),
                'Ret_5D': grp['_r1w'].mean(),
                'Ret_20D': grp['_r1m'].mean(),  # Uses 1 Month Return % per preference
                'Adv_5D_Cnt': adv_cnt,
                'Adv_5D_Pct': adv_cnt / cnt if cnt > 0 else 0.0,
                'Tickers': ", ".join(sorted(grp['Symbol'].tolist()))
            })

        df_themes = pd.DataFrame(theme_rows)
        df_themes['Turnover_45'] = pct_0_1(df_themes['Total_Vol_Cr']) * 45.0
        df_themes['Breadth_25'] = pct_0_1(df_themes['Stock_Count']) * 25.0
        momo_blend = (
            0.15 * pct_0_1(df_themes['Ret_1D'].fillna(0)) +
            0.35 * pct_0_1(df_themes['Ret_5D'].fillna(0)) +
            0.20 * pct_0_1(df_themes['Ret_20D'].fillna(0)) +
            0.30 * pct_0_1(df_themes['Adv_5D_Pct'].fillna(0))
        )
        df_themes['Momentum_30'] = momo_blend * 30.0
        df_themes['Heat_Raw'] = df_themes['Turnover_45'] + df_themes['Breadth_25'] + df_themes['Momentum_30']
        df_themes = df_themes.sort_values(['Heat_Raw', 'Momentum_30'], ascending=False).reset_index(drop=True)
        df_themes['Theme_Rank'] = np.arange(1, len(df_themes) + 1)
        df_themes['Emerging'] = np.where(
            (df_themes['Stock_Count'] >= 2) & (df_themes['Momentum_30'] >= 21.0) & (df_themes['Theme_Rank'] > 3),
            "Yes", ""
        )

        theme_heat_map = df_themes.set_index('Theme')['Heat_Raw'].to_dict()
        theme_rank_map = df_themes.set_index('Theme')['Theme_Rank'].to_dict()

        # --- 11B. STOCK FINAL RANKING (0-100: MOMO+RS + EFFICIENCY + LIQUIDITY + BONUS) ---
        df_ll['MOMO_RS_Raw'] = (
            0.40 * pct_0_1(df_ll['_w3m'].fillna(0)) +
            0.30 * pct_0_1(df_ll['_c12m'].fillna(0)) +
            0.15 * pct_0_1(df_ll['_rs20'].fillna(0)) +
            0.15 * pct_0_1(df_ll['_r1m'].fillna(0))
        ) * 25.0

        df_ll['EFFICIENCY_Raw'] = df_ll['_er20'].fillna(0).clip(0.0, 1.0) * 25.0

        log_vol = np.log10(df_ll['_vol_cr'].clip(lower=1.0))
        lv_min, lv_max = log_vol.min(), log_vol.max()
        if lv_max > lv_min:
            df_ll['LIQUIDITY_Raw'] = 1.0 + 23.0 * ((log_vol - lv_min) / (lv_max - lv_min))
        else:
            df_ll['LIQUIDITY_Raw'] = 12.5

        df_ll['Theme_Rank'] = df_ll['_theme'].map(theme_rank_map).fillna(len(df_themes)).astype(int)
        df_ll['BONUS_Raw'] = df_ll['_theme'].map(theme_heat_map).fillna(0.0) * 0.25
        df_ll['FINAL_Raw'] = df_ll['MOMO_RS_Raw'] + df_ll['EFFICIENCY_Raw'] + df_ll['LIQUIDITY_Raw'] + df_ll['BONUS_Raw']

        df_ll = df_ll.sort_values(['FINAL_Raw', 'MOMO_RS_Raw'], ascending=False).reset_index(drop=True)
        df_ll['Rank'] = np.arange(1, len(df_ll) + 1)

        # 9 / 21 / 50 EMA Order & Status
        def classify_ema_9_21_50(row):
            e9, e21, e50 = row['_ema9'], row['_ema21'], row['_ema50']
            if pd.isna(e9) or pd.isna(e21) or pd.isna(e50):
                return "N/A", "Mediocre"
            pairs = sorted([('9', e9), ('21', e21), ('50', e50)], key=lambda x: x[1], reverse=True)
            order_str = f"{pairs[0][0]} > {pairs[1][0]} > {pairs[2][0]}"
            if e9 > e21 > e50:
                status = "Leading"
            elif e50 > e21 > e9:
                status = "Lagging"
            else:
                status = "Mediocre"
            return order_str, status

        ema_res = df_ll.apply(classify_ema_9_21_50, axis=1)
        df_ll['EMA_Order'] = [x[0] for x in ema_res]
        df_ll['EMA_Status'] = [x[1] for x in ema_res]

        # 1-Day Rank Delta (preserves existing deltas on same-day reruns)
        prev_rank_map = {}
        prev_delta_map = {}
        prev_as_of = ""
        try:
            ll_ws_prev = spreadsheet.worksheet("Liquid_Leaders")
            prev_recs = ll_ws_prev.get_all_records()
            if prev_recs:
                prev_as_of = str(prev_recs[0].get('As_Of_Date', '')).strip()
                for pr in prev_recs:
                    psym = str(pr.get('Symbol', '')).strip().upper()
                    if psym:
                        try:
                            prev_rank_map[psym] = int(pr.get('Rank', 0))
                        except Exception:
                            pass
                        prev_delta_map[psym] = str(pr.get('Rank_1D', '—'))
        except Exception:
            pass

        rank_1d_list = []
        for _, row in df_ll.iterrows():
            sym = row['Symbol']
            curr_r = int(row['Rank'])
            if prev_as_of == market_close_date and sym in prev_delta_map:
                rank_1d_list.append(prev_delta_map[sym])
            elif prev_rank_map:
                if sym in prev_rank_map and prev_rank_map[sym] > 0:
                    diff = prev_rank_map[sym] - curr_r
                    rank_1d_list.append(f"+{diff}" if diff > 0 else ("0" if diff == 0 else str(diff)))
                else:
                    rank_1d_list.append("NEW")
            else:
                rank_1d_list.append("—")
        df_ll['Rank_1D'] = rank_1d_list

        # Format Liquid_Leaders output (includes Stock Detail columns for 1-call WebApp speed)
        ll_out_df = pd.DataFrame({
            'Rank': df_ll['Rank'],
            'Rank_1D': df_ll['Rank_1D'],
            'Symbol': df_ll['Symbol'],
            'FINAL': df_ll['FINAL_Raw'].round(2),
            'MOMO_RS': df_ll['MOMO_RS_Raw'].round(2),
            'EFFICIENCY': df_ll['EFFICIENCY_Raw'].round(2),
            'LIQUIDITY': df_ll['LIQUIDITY_Raw'].round(2),
            'BONUS': df_ll['BONUS_Raw'].round(2),
            'EMA_Order': df_ll['EMA_Order'],
            'EMA_Status': df_ll['EMA_Status'],
            'Theme': df_ll['_theme'],
            'Theme_Rank': df_ll['Theme_Rank'],
            'Close': df_ll['_close'].round(2),
            'ADR_Pct': df_ll['_adr'].round(2),
            'Avg_Rupee_Vol_Cr': df_ll['_vol_cr'].round(2),
            'Ret_1D': df_ll['_r1d'].round(2),
            'Ret_1W': df_ll['_r1w'].round(2),
            'Ret_1M': df_ll['_r1m'].round(2),
            'Webster_3M_RS': df_ll['Webster 3M RS'],
            'Classic_12M_RS': df_ll['Classic 12M RS'],
            'RS_Off_52W_High': df_ll.get('RS Line % off 52W High', ''),
            'EMA9_ATR': df_ll.get('9 EMA (ATR)', ''),
            'EMA21_ATR': df_ll.get('21 EMA (ATR)', ''),
            'EMA50_ATR': df_ll.get('50 EMA (ATR)', ''),
            'Curr_Qtr_OPM': df_ll.get('Curr Qtr OPM %', 'N/A'),
            'OPM_YoY_Chg': df_ll.get('OPM YoY Chg (pp)', 'N/A'),
            'As_Of_Date': market_close_date
        }).replace([np.inf, -np.inf], np.nan).fillna("")

        try:
            ll_ws = spreadsheet.worksheet("Liquid_Leaders")
            ll_ws.clear()
        except Exception:
            ll_ws = spreadsheet.add_worksheet(title="Liquid_Leaders", rows="150", cols="30")
        ll_ws.update(values=[ll_out_df.columns.values.tolist()] + ll_out_df.values.tolist(), range_name='A1', value_input_option='USER_ENTERED')
        ll_ws.freeze(rows=1)
        ll_ws.format('A1:AA1', {'textFormat': {'bold': True, 'foregroundColor': {'red': 1, 'green': 1, 'blue': 1}}, 'backgroundColor': {'red': 0.08, 'green': 0.14, 'blue': 0.24}})

        # Format Liquid_Theme_Heat output
        th_out_df = pd.DataFrame({
            'Theme_Rank': df_themes['Theme_Rank'],
            'Theme': df_themes['Theme'],
            'Heat_Score': df_themes['Heat_Raw'].round(2),
            'Turnover_45': df_themes['Turnover_45'].round(2),
            'Breadth_25': df_themes['Breadth_25'].round(2),
            'Momentum_30': df_themes['Momentum_30'].round(2),
            'Stock_Count': df_themes['Stock_Count'],
            'Ret_1D': df_themes['Ret_1D'].round(2),
            'Ret_5D': df_themes['Ret_5D'].round(2),
            'Ret_20D': df_themes['Ret_20D'].round(2),
            'Adv_5D_Cnt': df_themes['Adv_5D_Cnt'],
            'Adv_5D_Str': df_themes['Adv_5D_Cnt'].astype(str) + "/" + df_themes['Stock_Count'].astype(str),
            'Emerging': df_themes['Emerging'],
            'Tickers': df_themes['Tickers'],
            'As_Of_Date': market_close_date
        }).replace([np.inf, -np.inf], np.nan).fillna("")

        try:
            th_ws = spreadsheet.worksheet("Liquid_Theme_Heat")
            th_ws.clear()
        except Exception:
            th_ws = spreadsheet.add_worksheet(title="Liquid_Theme_Heat", rows="150", cols="18")
        th_ws.update(values=[th_out_df.columns.values.tolist()] + th_out_df.values.tolist(), range_name='A1', value_input_option='USER_ENTERED')
        th_ws.freeze(rows=1)
        th_ws.format('A1:O1', {'textFormat': {'bold': True, 'foregroundColor': {'red': 1, 'green': 1, 'blue': 1}}, 'backgroundColor': {'red': 0.08, 'green': 0.14, 'blue': 0.24}})

        # --- 11C. EMA TIER TREND HISTORY (9/21/50 STACK ACROSS POOL + NIFTY 50) ---
        pool_tickers = [s + '.NS' for s in df_ll['Symbol'] if (s + '.NS') in close_data.columns]
        if pool_tickers and len(close_data) > 55:
            p_close = close_data[pool_tickers].ffill()
            p_valid = close_data[pool_tickers].notna()
            p_e9 = p_close.ewm(span=9, adjust=False).mean()
            p_e21 = p_close.ewm(span=21, adjust=False).mean()
            p_e50 = p_close.ewm(span=50, adjust=False).mean()

            is_lead = p_valid & (p_e9 > p_e21) & (p_e21 > p_e50)
            is_lag = p_valid & (p_e50 > p_e21) & (p_e21 > p_e9)
            is_med = p_valid & (~is_lead) & (~is_lag)

            n_valid = p_valid.sum(axis=1).replace(0, np.nan)
            lead_cnt = is_lead.sum(axis=1)
            lag_cnt = is_lag.sum(axis=1)
            med_cnt = is_med.sum(axis=1)

            nifty_aligned = nifty.reindex(p_close.index).ffill() if nifty is not None else pd.Series(np.nan, index=p_close.index)

            ema_hist_df = pd.DataFrame({
                'Date': p_close.index.strftime('%Y-%m-%d'),
                'Universe_N': n_valid.fillna(0).astype(int),
                'Leading_Pct': ((lead_cnt / n_valid) * 100.0).round(1),
                'Lagging_Pct': ((lag_cnt / n_valid) * 100.0).round(1),
                'Mediocre_Pct': ((med_cnt / n_valid) * 100.0).round(1),
                'Leading_Cnt': lead_cnt.astype(int),
                'Lagging_Cnt': lag_cnt.astype(int),
                'Mediocre_Cnt': med_cnt.astype(int),
                'Nifty_Close': nifty_aligned.round(2)
            }).iloc[50:].dropna(subset=['Leading_Pct']).replace([np.inf, -np.inf], np.nan).fillna("")

            try:
                et_ws = spreadsheet.worksheet("EMA_Tier_Trend_History")
                et_ws.clear()
            except Exception:
                et_ws = spreadsheet.add_worksheet(title="EMA_Tier_Trend_History", rows="600", cols="12")
            et_ws.update(values=[ema_hist_df.columns.values.tolist()] + ema_hist_df.values.tolist(), range_name='A1', value_input_option='USER_ENTERED')
            et_ws.freeze(rows=1)
            et_ws.format('A1:I1', {'textFormat': {'bold': True, 'foregroundColor': {'red': 1, 'green': 1, 'blue': 1}}, 'backgroundColor': {'red': 0.08, 'green': 0.14, 'blue': 0.24}})

        print(f" -> Liquid Leaders ({len(ll_out_df)} stocks), Theme Heat ({len(th_out_df)} themes), & EMA Trend tabs updated!", flush=True)
except Exception as e:
    print(f" -> Could not build Liquid Leaders tabs: {e}", flush=True)

print("\n✅ Success! Systems completely aligned.", flush=True)
