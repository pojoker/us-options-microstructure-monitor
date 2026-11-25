# 美股期权微观结构与流动性踩踏实时监控
# US Options Microstructure & Liquidity Cascade Live Monitor

```sh
./start.sh
```

打开 [本地仪表盘](http://127.0.0.1:8788)。Open the [local dashboard](http://127.0.0.1:8788).
默认仅监听 `127.0.0.1:8788`。Use `./start.sh --port 8790` or set `PORT` to change the port.

## 使用与数据

- 顶部控制条每 60 秒读取服务器缓存，可关闭自动刷新或立即刷新。点击历史图表、日期或表格行可回放；滑块与五个情景在压力测试模式内更新指标、图表、阶段和复盘清单。保存手动校准会覆盖当日的展示值和评分，原始快照继续保留。
- CBOE SKEW 和三项全市场 P/C 使用最近发布的官方日终数据。Yahoo Finance 盘中数据使用 5 分钟价格栏，披露的时间是栏起始时间。日期回放中的 Yahoo Finance 价格使用未后复权日线。
- BS 期权链以 OI 加权，缺失时用成交量，Call/Put 分别取正/负 Gamma。最多采样八个到期日，包含最近四个和约 14、21、35、45 天的代表性期限。Delta 指数用净理论 Delta 成交额除以总绝对理论 Delta 成交额，再乘 150。模型没有成交方方向数据。SPX P/C 提示仅对应这批合约的成交量。
- 日频 Gamma 来自 SqueezeMetrics。GEX 采用每 1% Gamma 的 10 倍线性换算，历史 Delta 指数使用 DIX、Gamma、SPX 日收益、指数及个股 P/C 的公开模型。每项指标可查看来源、观测时间与公式。压力指数和阶段规则沿用参考页面，历史图中的 40 和 70 是评分警戒参考线。

## Run and maintain

The standalone server uses the specified Python and the installed `yfinance` package. It serves Chart.js, styles and font subsets locally. The public feeds require internet access. The UI and APIs can serve stored closes during upstream interruptions and show observation dates beside the values.

```sh
/Users/jowang/miniconda3/bin/python3 scripts/update_daily.py --backfill-days 45
/Users/jowang/miniconda3/bin/python3 scripts/update_daily.py
/Users/jowang/miniconda3/bin/python3 -m unittest discover -v
```

The backfill argument counts US trading sessions. On first launch the server warms its cache in the background. While running, it refreshes quotes about once a minute, eligible SPX chains about every five minutes and daily data every 30 minutes. It retains completed trading dates in `data/history.jsonl` and their source observations in `data/snapshots/`. A chain can be captured to a provisional snapshot during the session and merged into the daily row after a close is published. Options statistics responses and manual calibrations live in `data/cboe_pcr_cache.json` and `data/overrides.json`.

Run `scripts/install_launchd.sh` to opt into the macOS daily updater with the server closed. The launcher checks every 30 minutes and the updater gates collection on 16:00 ET or later, with retries as providers publish data. Use `scripts/install_launchd.sh --print` to inspect the plist.

### API and verification

```sh
curl -fsS http://127.0.0.1:8788/api/health
curl -fsS http://127.0.0.1:8788/api/dashboard
curl -fsS -X POST 'http://127.0.0.1:8788/api/refresh?include_chain=1&sync_history=1'
/Users/jowang/miniconda3/bin/python3 -m tests.verify_live
```

Send JSON to `POST /api/override` with `{"date":"live","values":{"dealerGamma":-4.5}}` or a specific `YYYY-MM-DD` date. Use `{"date":"YYYY-MM-DD","clear":true}` to remove all calibrations for a date, or a `null` indicator value to remove one.

The optional browser checks use Python Playwright with Chromium. They exercise a temporary copy of the history.

```sh
/Users/jowang/miniconda3/bin/python3 -m tests.verify_browser
```

The checked-in stylesheet is generated from `web/theme.css` and `web/tailwind.config.cjs` for a runtime with no build step. To regenerate after adding frontend utility classes, run `npx tailwindcss@3.4.17 -i web/theme.css -c web/tailwind.config.cjs -o web/styles.css --minify`.
