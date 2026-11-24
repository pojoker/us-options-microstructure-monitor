# Project Specification: US Options Microstructure & Liquidity Cascade Live Monitor

## 1. Objective
Build a standalone, institutional-grade local web application (**美股期权微观结构与流动性踩踏实时监控仪表盘**) in this directory (`/Users/jowang/.gemini/antigravity/scratch/us-options-microstructure-dashboard`).

It upgrades the static single-day reference page in `reference/original_dashboard.html` into a **live, real-time updating standalone web app** that:
1. Displays **real-time / intraday-updating** data for the US options microstructure dashboard (auto-refreshing every 60 seconds with manual refresh and clear per-metric freshness/provenance).
2. Displays **past 1+ month (≥30 trading days)** of real historical daily data with interactive multi-view trend charts, a compact daily history table, and **one-click date replay** (clicking any date replays that day's full dashboard state).
3. Automatically **persists each new trading day** into idempotent local storage (`data/history.jsonl` + `data/snapshots/YYYY-MM-DD.json`) so new daily observations accumulate automatically every day.

## 2. Architecture Heritage (Reference Local Projects)
Follow the clean engineering patterns already proven in the user's existing local projects (read-only reference, do NOT modify them):
- `/Volumes/移动硬盘/gold-live-dashboard/app.py`: lightweight Python `ThreadingHTTPServer`, in-memory TTL cache, graceful partial-source degradation, zero heavy build tooling required to run.
- `/Volumes/移动硬盘/market-constraint-auditor/scripts/capture_snapshot.py` & `skills/market-constraint-auditor/scripts/fetch_prices.py`: `yfinance` via `/Users/jowang/miniconda3/bin/python3`, idempotent per-day snapshots (`data/snapshots/YYYY-MM-DD.json`) + rolling `data/history.jsonl`, explicit per-metric source provenance & freshness metadata, and an optional macOS `launchd` installer script (`scripts/install_launchd.sh`).

## 3. Runtime & Dependencies
- Target Python interpreter: `/Users/jowang/miniconda3/bin/python3` (already has `yfinance`, `pandas`, `numpy`, `requests`).
- Keep dependencies minimal: use Python standard library (`http.server`, `math`, `json`, `csv`, `urllib`, `threading`, `datetime`, `pathlib`) + `yfinance` (already installed). Compute Black-Scholes Gamma & Delta using pure `math` (`math.exp`, `math.sqrt`, `math.log`, `math.erf`) so there is zero dependency fragility.
- Default port: `8788` (configurable via `PORT` env var or `--port`), bound to `127.0.0.1`.

## 4. Verified Free Public Data Sources (All 14 Indicators)
All endpoints below have been verified live (HTTP 200) on this machine:

### A. Historical Daily Series (Backfill ≥35 trading days / ~55 calendar days + daily incremental)
1. **CBOE Official Index Daily History CSVs** (`https://cdn.cboe.com/api/global/us_indices/daily_prices/{SYM}_History.csv`):
   - `VIX_History.csv` (`CLOSE`) -> `vix`
   - `VVIX_History.csv` (`VVIX`) -> `vvix`
   - `VIX3M_History.csv` (`CLOSE`) -> `vix3m`, derived `vixVxv = vix / vix3m`
   - `VIX9D_History.csv` (`CLOSE`) -> `vix9d`, derived `vix9dVix = vix9d / vix`
   - `SKEW_History.csv` (`SKEW`) -> `skew`
   - `DSPX_History.csv` (`DSPX`) -> `dspx`
   - `VIXEQ_History.csv` (`VIXEQ`) -> `vixeq`, derived `vixeqVix = vixeq / vix`
   - Note: CBOE CSV dates are `MM/DD/YYYY` (parse carefully into `YYYY-MM-DD`). Fallback to `yfinance` (`^VIX`, `^VVIX`, `^VIX3M`, `^VIX9D`, `^SKEW`, `^DSPX`, `^VIXEQ`) if any CSV fails.
2. **Yahoo Finance (`yfinance`)**:
   - `NVDA` daily close -> `nvda`
   - `^GSPC` daily close -> `spx` (context & overlay in 30D Stress chart)
3. **CBOE Official Daily Options Market Statistics JSON** (`https://cdn.cboe.com/data/us/options/market_statistics/daily/{YYYY-MM-DD}_daily_options`):
   - From `ratios` array, parse:
     - `"EQUITY PUT/CALL RATIO"` -> `pcEquity`
     - `"TOTAL PUT/CALL RATIO"` -> `pcTotal`
     - `"INDEX PUT/CALL RATIO"` -> `pcIndex`
     - Also optionally capture `"SPX + SPXW + SPXO PUT/CALL RATIO"` as extra metadata.
   - Cache downloaded daily JSON ratios locally in `data/cboe_pcr_cache.json` so historical days are fetched only once and weekends/holidays (HTTP 403/404) are handled cleanly without slowing startup. Use bounded parallel fetching (`ThreadPoolExecutor`) during initial backfill.
4. **SqueezeMetrics Official Free Historical CSV** (`https://squeezemetrics.com/monitor/static/DIX.csv`):
   - Columns: `date,price,dix,gex`
   - `dealerGamma` (`$B` per 1% SPX move): `round(float(gex) / 1e9, 2)` — authentic official SqueezeMetrics SPX Dealer Aggregate Gamma!
   - Store `dix` (`float(dix)`) as auxiliary context in each daily record.
   - For historical backfilled days (before local daily snapshots exist):
     - `spxGex` (`$B`): transparently scaled from SqueezeMetrics GEX (`round(dealerGamma * 10.0, 1)` representing 10%-move tail notional exposure, OR clearly labeled `SqueezeMetrics 换算估算`; never pretend it is SpotGamma proprietary data).
     - `netDelta` (`[-150, +150]` index): compute a transparent, deterministic microstructure proxy from SqueezeMetrics `dix`, `dealerGamma`, SPX daily % return, and CBOE `pcIndex`/`pcEquity` deviation, clamped to `[-150, 150]`, clearly labeled `公开模型估算 (Proxy)`.
   - Once the local server/daily job captures a day's live `^SPX` option-chain Black-Scholes computation, persist those BS values into that day's snapshot while retaining raw `squeezemetrics_gex` & `squeezemetrics_dix` alongside them.

### B. Real-Time / Intraday Live Layer
- **Fast Intraday Quotes (TTL cache = 60s)**:
  - Use `yfinance` to fetch latest intraday/session values for `^VIX`, `^VVIX`, `^VIX3M`, `^VIX9D`, `^DSPX`, `^VIXEQ`, `NVDA`, `^GSPC`.
  - Compute live `vixVxv = vix / vix3m`, `vix9dVix = vix9d / vix`, `vixeqVix = vixeq / vix`.
  - Gracefully fall back to the latest EOD value from CBOE/history if Yahoo is temporarily rate-limited or outside market hours, and clearly record `cadence` (`live_intraday` vs `eod_official` vs `bs_chain_live` vs `model_proxy`) and `as_of` timestamp for every single indicator!
- **Live Intraday SPX Option Chain Black-Scholes Greeks (TTL cache = 300s)**:
  - Use `yfinance` `yf.Ticker("^SPX")` across the nearest 6–8 expiration dates (covering 0DTE through ~35–45 DTE, which carries the vast majority of dealer gamma).
  - For each call/put contract with valid `strike`, `openInterest > 0` (or `volume > 0`), and `impliedVolatility > 0.01`:
    - Compute Black-Scholes `gamma` and `delta` (using `r = 0.045`, `T = max(dte_years, 1/252/6.5)`).
    - Standard dealer positioning convention (dealers long calls, short puts):
      - Call GEX contribution: `+gamma * OI * 100 * S^2 * 0.01`
      - Put GEX contribution: `-gamma * OI * 100 * S^2 * 0.01`
    - Aggregate `bs_dealer_gamma_b` (`$B` per 1% SPX move), `bs_notional_gex_b` (`$B` scaled exposure), intraday SPX chain Put/Call volume ratio (`live_spx_pcr`), and volume-weighted Net Delta Flow (`bs_net_delta_index` normalized to `[-150, +150]`, plus raw `$M` flow in metadata).
  - Use live BS `dealerGamma`, `spxGex`, `netDelta` when valid & non-zero (during or after US session); otherwise gracefully fall back to latest SqueezeMetrics EOD values and mark provenance honestly.
- **EOD-Only Indicators (`skew`, `pcEquity`, `pcTotal`, `pcIndex`)**:
  - Carry forward latest official CBOE EOD values during intraday, tagged `CBOE EOD官方` with exact `as_of` date. Display `live_spx_pcr` (from live SPX option chain volume) as a helpful real-time intraday reference pill next to the P/C section!

## 5. Backend Design & API Endpoints
Structure the project cleanly:
- `app.py` — Standalone `ThreadingHTTPServer` web app serving the frontend and JSON APIs, with background startup warm-up / non-blocking refresh.
- `data_engine/` — Modular Python package:
  - `sources.py` — CBOE CSVs, CBOE daily market stats JSON (with local cache), SqueezeMetrics DIX/GEX CSV, `yfinance` intraday & history fetcher.
  - `options_bs.py` — Pure-math Black-Scholes Gamma/Delta + `^SPX` option-chain GEX / Dealer Gamma / Net Delta Flow calculator.
  - `scoring.py` — Python mirror of `computeStressIndex(values)` and `detectRegime(values)` matching `reference/original_dashboard.html` exactly (so historical 30D stress scores and regimes are computed consistently server-side too!).
  - `storage.py` — Idempotent persistence to `data/history.jsonl`, `data/snapshots/YYYY-MM-DD.json`, `data/cboe_pcr_cache.json`, and `data/overrides.json` (atomic temp-file + replace writes).
  - `service.py` — Orchestrates backfill, daily upsert, live cache (60s quotes / 300s option chain), thread-safe refresh, and override merging.
- `web/` — Frontend assets (`index.html`, `app.js`, `styles.css` or cleanly organized files served by `app.py`).
- `scripts/`:
  - `update_daily.py` — CLI tool (`--backfill-days 45` or default daily sync) to backfill/update local history cleanly.
  - `install_launchd.sh` — Generates/installs an optional macOS `launchd` plist to run `update_daily.py` daily after US market close (only runs when user invokes it).
- `tests/` — Comprehensive `unittest` / `pytest` suite.
- `start.sh` & `README.md` — One-command launcher and concise Chinese/English documentation.

### REST API Contract
- `GET /` — Serves the standalone dashboard HTML page.
- `GET /api/health` — Server status, cache timestamps, history date range & count, source health summary.
- `GET /api/dashboard` — Returns complete payload:
  - `live`: `{ as_of_utc, as_of_et, as_of_local, trading_date, values (14 keys), aux (spx, dix, live_spx_pcr, vix9d, vix3m, vixeq, bs_raw), stress_score, regime, provenance (per-indicator source, cadence, as_of, note), warnings }`
  - `history`: array of trailing 30+ trading days (ascending by `date`), each with `{ date, values (14 keys), aux (spx, dix, vix9d, vix3m, vixeq), stress_score, regime, provenance_summary, has_override }`
  - `overrides`: map of any user-saved daily manual overrides
- `POST /api/refresh` — Forces an immediate refresh of live quotes (and optional `?include_chain=1` / `?sync_history=1`), returning updated `/api/dashboard` payload.
- `POST /api/override` — Saves or clears manual override values for a given `date` (or `"live"`) in `data/overrides.json` (useful if the user wants to plug in SpotGamma/LSEG numbers for Dealer Gamma / GEX / Net Delta).

## 6. Frontend Design & UX Requirements
Base the UI faithfully on `reference/original_dashboard.html` (preserve its exact institutional clean light-slate aesthetic, typography, color tokens, 4-stage cards, 6-step negative feedback loop, 3 core charts, 14 interactive sliders, 5 scenario presets, and daily checklist), and seamlessly add:
1. **Top Live Control Strip (in sticky header)**:
   - Live status indicator (green pulsing dot when Live, amber when Replaying a historical date, indigo when Stress-Testing / What-If).
   - Last update timestamps (`美东 ET` + `本地时间`) + Auto-refresh toggle (`60s 自动刷新`) + `立即刷新` button.
   - `数据口径与溯源` button opening a clean drawer/modal listing all 14 indicators with their exact source, cadence badge (`LIVE` / `EOD官方` / `BS期权链` / `模型估算`), raw value, and `as_of`.
2. **NEW Section: 过去一个月历史趋势与每日回放 (30+ Trading Days History & Replay)**:
   - Place cleanly near the top (e.g., right below Section 1 or right above/integrated with Section 2 so the user immediately sees the past 1-month evolution!).
   - **Date Replay Bar**:
     - `回到实时最新` button
     - Date selector dropdown + `前一日` / `后一日` buttons + timeline scrubber slider across all available trading days.
     - Active date banner showing e.g. `当前查看：2026-11-19（历史回放）` vs `当前查看：实时最新（2026-11-24 盘中）`.
   - **Multi-Tab 30-Day Trend Chart (Chart.js)**:
     - Tab 1: `综合压力指数 & SPX` (Stress Score 0–100 + stage reference lines + SPX secondary Y axis)
     - Tab 2: `波动率与期限结构` (VIX, VVIX, VIX/VIX3M, VIX9D/VIX)
     - Tab 3: `离散与龙头` (VIXEQ/VIX, DSPX, NVDA)
     - Tab 4: `期权流量 P/C` (Equity P/C, Total P/C, Index P/C + redline thresholds)
     - Tab 5: `做市商敞口` (Dealer Agg Gamma, SPX GEX, Net Delta Flow, SqueezeMetrics DIX)
     - **Clickable chart points**: clicking any trading day on the 30-day chart immediately replays that day across the entire dashboard!
   - **Collapsible/Compact 30-Day Data Table**:
     - Shows recent trading days (newest first): Date, Stress Score, Stage badge, VIX, VIX/VIX3M, Equity P/C, Index P/C, Dealer Gamma (`$B`), SPX. Clicking any row replays that day.
3. **Enhanced Indicator Cards**:
   - Show a compact provenance badge on each of the 14 indicator cards (`LIVE` / `EOD` / `BS` / `PROXY` / `手动`) so the user always knows which numbers are live vs EOD vs model-derived.
   - Preserve full interactive slider stress-testing: moving any slider switches to `压力测试 (What-If)` mode with an instant `重置回当前日期/实时` button, AND an optional `保存为当日手动校准` button that persists via `POST /api/override`.
4. **Zero broken UI / Zero console errors**:
   - Works smoothly on desktop (1440px) and mobile/narrow viewports without horizontal overflow.
   - All charts resize cleanly and destroy/update without memory leaks or Chart.js errors.

## 7. Verification & Acceptance Criteria
Before finishing, you MUST run and verify ALL of the following:
1. Run `scripts/update_daily.py --backfill-days 45` and confirm `data/history.jsonl` contains **≥20 real trading days** of past-month data with valid values for all 14 indicators.
2. Run the full unit/integration test suite (`pytest` or `unittest`) and confirm **100% pass**.
3. Start `app.py` briefly, curl `/api/health` and `/api/dashboard`, verify valid JSON structure, live timestamps, non-empty 30-day history, and zero server tracebacks, then cleanly stop the test server process.
4. Ensure `reference/original_dashboard.html` remains untouched.
