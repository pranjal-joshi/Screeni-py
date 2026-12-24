| |
| :-: |
| ![Screeni-py](https://user-images.githubusercontent.com/6128978/217816268-74c40180-fc47-434d-938b-3639898ee3e0.png) |
| [![GitHub release (latest by date)](https://img.shields.io/github/v/release/pranjal-joshi/Screeni-py?style=for-the-badge)](https://github.com/pranjal-joshi/Screeni-py/releases/latest) [![GitHub all releases](https://img.shields.io/github/downloads/pranjal-joshi/Screeni-py/total?color=Green&label=Downloads&style=for-the-badge)](#) ![Docker Pulls](https://img.shields.io/docker/pulls/joshipranjal/screeni-py?style=for-the-badge&logo=docker) [![GitHub](https://img.shields.io/github/license/pranjal-joshi/Screeni-py?style=for-the-badge)](https://github.com/pranjal-joshi/Screeni-py/blob/main/LICENSE) [![CodeFactor](https://www.codefactor.io/repository/github/pranjal-joshi/screeni-py/badge?style=for-the-badge)](https://www.codefactor.io/repository/github/pranjal-joshi/screeni-py) [![MADE-IN-INDIA](https://img.shields.io/badge/MADE%20WITH%20%E2%9D%A4%20IN-INDIA-orange?style=for-the-badge)](https://en.wikipedia.org/wiki/India) [![BADGE](https://img.shields.io/badge/PULL%20REQUEST-GUIDELINES-red?style=for-the-badge)](https://github.com/pranjal-joshi/Screeni-py/blob/new-features/CONTRIBUTING.md) |
| [![Screenipy Test - New Features](https://github.com/pranjal-joshi/Screeni-py/actions/workflows/workflow-test.yml/badge.svg?branch=new-features)](https://github.com/pranjal-joshi/Screeni-py/actions/workflows/workflow-test.yml) [![Screenipy Build - New Release](https://github.com/pranjal-joshi/Screeni-py/actions/workflows/workflow-build-matrix.yml/badge.svg)](https://github.com/pranjal-joshi/Screeni-py/actions/workflows/workflow-build-matrix.yml) |
| ![Windows](https://img.shields.io/badge/Windows-0078D6?style=for-the-badge&logo=windows&logoColor=white) ![Linux](https://img.shields.io/badge/Linux-FCC624?style=for-the-badge&logo=linux&logoColor=black) ![Mac OS](https://img.shields.io/badge/mac%20os-D3D3D3?style=for-the-badge&logo=apple&logoColor=000000) ![Docker](https://img.shields.io/badge/docker-%230db7ed.svg?style=for-the-badge&logo=docker&logoColor=white) |
| <img width="240" src="https://user-images.githubusercontent.com/6128978/217814499-7934edf6-fcc3-46d7-887e-7757c94e1632.png"><h2>Scan QR Code to join [Official Telegram Group](https://t.me/+0Tzy08mR0do0MzNl) for Additional Discussions</h2> |

| **YouTube** | **Use** | **Discussion** | **Bugs/Issues** | **Documentation** |
| :---: | :---: | :---: | :---: | :---: |
| [![youtube](https://github.com/pranjal-joshi/Screeni-py/assets/6128978/9673bbcf-4798-48f4-918d-692b90e28d37)](https://www.youtube.com/playlist?list=PLsGnKKT_974J3UVS8M6bxqePfWLeuMsBi) | [![docker](https://github.com/pranjal-joshi/Screeni-py/assets/6128978/f44054b8-9fcb-465c-a38b-63f6ecc4a0c9)](https://hub.docker.com/r/joshipranjal/screeni-py/tags) | [![meeting](https://user-images.githubusercontent.com/6128978/149935812-31266023-cc5b-4c98-a416-1d4cf8800c0c.png)](https://github.com/pranjal-joshi/Screeni-py/discussions) | [![warning](https://user-images.githubusercontent.com/6128978/149936142-04d7cf1c-5bc5-45c1-a8e4-015454a2de48.png)](https://github.com/pranjal-joshi/Screeni-py/issues?q=is%3Aissue) | [![help](https://user-images.githubusercontent.com/6128978/149937331-5ee5c00a-748d-4fbf-a9f9-e2273480d8a2.png)](https://github.com/pranjal-joshi/Screeni-py/blob/main/README.md#what-is-screeni-py) |
| Watch our [YouTube](https://www.youtube.com/playlist?list=PLsGnKKT_974J3UVS8M6bxqePfWLeuMsBi) playlist | Get started quickly using Docker | Join/Read the Community Discussion | Raise an Issue about a Problem | Get Help about Usage |

<!-- ## [**Click to Download the Latest Version**](https://github.com/pranjal-joshi/Screeni-py/releases/latest) -->

---

## What is Screeni-py?

### A Python-based stock screener for NSE, India

**Screenipy** is an advanced stock screener to find potential breakout stocks from NSE and tell its possible breakout values. It also helps to find the stocks that are consolidating and may breakout, or the particular chart patterns that you're looking for specifically to make your decisions.
Screenipy is totally customizable and it can screen stocks with the settings that you have provided.

## Momentum Terminal (Windows / macOS / Linux)

Screens a universe, shows candles with volume and volume profile, sizes the trade from the rupees you are willing to lose, then records a paper trade or sends the order to Zerodha Kite.

**Download:** from version 3.1.0, the [latest release](https://github.com/pranjal-joshi/Screeni-py/releases/latest) has stand-alone builds that need no Python. Unpack the file for your system and run `screenipy-tui` (`screenipy-tui.exe` on Windows). See [INSTALLATION.md](INSTALLATION.md) for the warning that macOS or Windows may show first.

**Or from source**, with [uv](https://docs.astral.sh/uv/) installed (`brew install uv`, or `winget install astral-sh.uv` on Windows):

| | Terminal | Classic menu | Classic browser app |
| :-- | :-- | :-- | :-- |
| macOS / Linux | `./screenipy` | `./screenipy cli` | `./screenipy gui` |
| Windows | `screenipy.cmd` | `screenipy.cmd cli` | `screenipy.cmd gui` |

On macOS you can also double-click `Screenipy.command`. Python 3.13 and the dependencies are installed into `.venv` on first run.

**Or in Docker**, for screening and paper trades. Kite login needs a browser on the same machine, so it does not work inside a container:

```bash
docker run -it -v screenipy-data:/root/.screenipy --entrypoint /bin/bash joshipranjal/screeni-py:latest -c "run_screenipy.sh --tui"
```

Use a terminal at least 130 columns wide; on Windows, Windows Terminal. Press `?` inside for all keys.

**Setups:** VCP, 50-day breakout, pocket pivot, EMA pullback and squeeze. By default only *leaders* are listed: stocks passing all six trend-template rules with relative strength of 70 or more in the chosen universe.

**Sizing:** set capital and limits with `s`. Quantity is the smallest allowed by risk per trade (`1%` or `1500` rupees, charges included), position size, total open risk, available cash and liquidity.

**Kite:** press `k` and choose how to connect. No API key is needed.

| | Kite CLI (first choice) | Browser (Kite MCP, the fallback) |
|---|---|---|
| Log in | User ID, password and 2FA code, typed into Zerodha's own program | On Kite's page in your browser |
| Before a buy is placed | You type the symbol. **Kite does not ask again** | You type the symbol, then approve it on Kite's page |
| When Kite refuses | Shows Kite's reason | Often no reason |

[Kite CLI](https://github.com/zerodha/kite-cli) is Zerodha's program. The first time, one tested version is downloaded from its release page to `~/.screenipy/bin` and checked against its published checksum. If Kite CLI is not logged in at start, a browser login from the same day is used instead. A request that failed on one is never repeated on the other.

For every order you type the symbol to confirm. That one confirmation also covers a stop + target GTT, placed automatically when the buy fills. This only happens while the terminal is open and Kite is connected; Kite ends its login at 6 every morning, so press `k` again before the open. An older login can still show your account while Kite refuses new GTTs; the red bar then says so, and the GTT is placed after a new login. Until the journal says *Protected*, the shares have no stop. Pending live trades stay in the journal and are checked every few seconds against your Kite orders, positions and holdings, so a buy that filled while the terminal was closed gets its GTT when you reopen and connect, also on a later day. If the price is already past the stop or target, or the shares cannot be matched to the order, nothing is sent and a flashing red/yellow bar with a bell tells you what to do. Press `h` for your Kite positions and holdings with P&L next to our stop and target; the same red bar appears if a stop or target was reached but you still hold the shares, or if the GTT is gone. `d` deletes a journal row, and offers to cancel the order first if it is still in Kite. No language model takes part in orders. Tokens, limits and the trade journal stay in `~/.screenipy`.

### What it looks like

Prices and setups below are real market data for 23 Dec 2026. Every order, position, balance and P&L is **invented demo data** from a simulated Kite, and no stock shown is a recommendation.

> Placing the stop + target GTT has worked on a real Kite account, but no real one has triggered yet. After every fill, check in Kite that both exist.

**Ranked setups, chart and trade plan.** Pick a stock on the left to see its candles, moving averages, volume and volume by price, with entry (E), stop (S) and target (T) drawn on the chart. The plan below shows the quantity, and the rupees you lose at the stop or make at the target. The mouse wheel zooms, dragging moves through time and hovering shows a candle's prices; with keys, `+` `-` zoom, `[` `]` pan and `i` reads candles with the arrows. The last candle moves with Kite's price in market hours while you are connected. `w` switches to weekly, `v` hides the volume profile, `t` picks one setup type and `e` edits the plan.

![Terminal with a ranked list of setups on the left, a candlestick chart with volume profile on the right and a sized trade plan below it](screenshots/tui/main.png)

**Why a stock is listed.** The *Why* tab shows each setup found with its entry and stop, which trend rules pass or fail, turnover, delivery percentage and RSI. The score only sorts the list; it is not a probability of success.

![Why tab listing two setups, the trend rules that passed, turnover, delivery and RSI for one stock](screenshots/tui/why.png)

**Confirm before anything is sent.** `b` shows the exact order, its planned loss and the stop + target GTT that follows the fill. You type the symbol to continue; with the browser connection you then also approve the buy in Kite. *(Demo order and balance.)*

![Order confirmation dialog with quantity, trigger, order value, planned loss, stop and target, asking the user to type the symbol](screenshots/tui/confirm.png)

**Journal with pending orders.** `j` lists paper and live trades, with unfinished live ones on top. `o` reopens the approval page, `x` cancels a waiting order, `g` retries a GTT that was not placed and `d` deletes a row. *(Demo trades.)*

![Journal tab with one order awaiting approval, one working, one paper trade and two protected trades](screenshots/tui/journal.png)

**Positions and P&L.** `h` shows your Kite positions and holdings with P&L before charges, next to the stop and target. Shares bought outside this app are listed too. *(Demo positions.)*

![Positions tab with quantity, profit and loss, price, average, stop, target and status for three demo positions](screenshots/tui/positions.png)

**Alert when an exit did not happen.** If a stop or target is reached during market hours but the shares are still in your account, a bar flashes red and yellow and the terminal bell rings. The app does not sell for you; exit in Kite. *(Demo position.)*

![Red alert bar saying a stop was reached but some shares are still held because the GTT order did not fill](screenshots/tui/alert.png)

**Does it work?** `./screenipy backtest` repeats the study. Over five years to December 2026 on current Nifty 500 members, 20-day returns relative to the average member were:

| Stocks | Excess return | t | since Dec 2024 |
| :--- | ---: | ---: | ---: |
| Leaders, any setup or none | +0.93% | 3.6 | +0.48% |
| VCP + leader | +1.13% | 2.3 | +0.52% |
| Squeeze + leader | +0.96% | 1.4 | +0.69% |
| Breakout + leader | +0.93% | 0.2 | +0.94% |
| EMA pullback + leader | +0.80% | 1.8 | +0.20% |
| Pocket pivot + leader | +0.25% | 0.7 | +0.37% |
| VCP rule before v3.1 | -0.41% | -1.8 | -0.12% |

Most of the edge comes from the leader filter, not from the pattern. Simulated trades with these stops won 34-46% of the time, and since December 2024 most setups lost money after costs. Using today's index members overstates past returns. Treat the list as a shortlist to study, not as signals to follow.

## How to use? (New Version - GUI Based)

[![Screeni-py - Detailed Installation Guide](https://markdown-videos-api.jorgenkh.no/url?url=https%3A%2F%2Fyoutu.be%2F2HMN0ac4H20)](https://youtu.be/2HMN0ac4H20)
[![Screeni-py - Configuration and Usage | Screenipy - Python NSE Stock Screener](https://markdown-videos-api.jorgenkh.no/url?url=https%3A%2F%2Fyoutu.be%2FJCn6z1A7INI)](https://youtu.be/JCn6z1A7INI)
[![Screeni-py - How to install Software Updates? | Screenipy - Python NSE Stock Screener](https://markdown-videos-api.jorgenkh.no/url?url=https%3A%2F%2Fyoutu.be%2FT41m13iMyJc)](https://youtu.be/T41m13iMyJc)

* Install Docker Desktop and pull the `latest` docker image from the [release](https://github.com/pranjal-joshi/Screeni-py/releases/latest) page.
* Checkout this [YouTube Video](https://youtu.be/2HMN0ac4H20) for detailed installation guide.
  
<img width="1438" alt="image" src="https://github.com/pranjal-joshi/Screeni-py/assets/6128978/2016be00-5892-4735-8ab3-5f5b70add103">
<img width="1438" alt="image" src="https://github.com/pranjal-joshi/Screeni-py/assets/6128978/28947290-7f42-4f6f-9fc0-0bae1ee6d6f4">
<img width="1438" alt="image" src="https://github.com/pranjal-joshi/Screeni-py/assets/6128978/857f8acc-a4e8-4b86-a748-c26057b0e8b1">
<img width="1438" alt="image" src="https://github.com/pranjal-joshi/Screeni-py/assets/6128978/360b5faa-f4f4-4df6-bec1-90985889bee6">
<img width="1438" alt="image" src="https://github.com/pranjal-joshi/Screeni-py/assets/6128978/99903d67-d450-4c04-93ae-1f5bb4b905a5">

## How to use? (Older Version - CLI Based - DEPRECATED)

* Download the suitable file according to your OS or install Docker Desktop and pull the `latest` docker image.
* Linux & Mac users should make sure that the `screenipy.bin or screenipy.run` has `execute` permission.
* **Run** the file. The following window will appear after a brief delay.

    ![home](screenshots/screenipy_demo.gif)

* **Configure** the parameters as per your requirement using `Option > 8`.

    ![config](screenshots/config.png)

* Following are the screenshots of screening and output results.

    ![screening](screenshots/screening.png)
    ![results](screenshots/results.png)
    ![done](screenshots/done.png)

* Once done, you can also save the results in an Excel file.

## Understanding the Result Table

The Result table contains a lot of different parameters which can be pretty overwhelming to the new users, so here's the description and significance of each parameter.

| Sr | Parameter | Description | Example |
|:---:|:---:|:---|:---|
|1|**Stock**|This is a NSE scrip symbol. If your OS/Terminal supports unicode, You can directly open **[TradingView](https://in.tradingview.com/)** charts by pressing `Ctrl+Click` on the stock name.|[TATAMOTORS](https://in.tradingview.com/chart?symbol=NSE%3ATATAMOTORS)|
|2|**Consolidating**|It gives the price range in which stock is trading since last `N` days. `N` is configurable and can be modified by executing `Edit User Configuration` option.|If stock is trading between price 100-120 in last 30 days, Output will be `Range = 20.0 %`|
|3|**Breakout (N Days)**|This is pure magic! The `BO` is Breakout level in last N days while `R` is the next resistance level if available. An investor should consider both BO & R level to decide entry/exits in their trades.|`B:302, R:313`(Breakout level is 100 & Next resistance is 102)|
|4|**LTP**|LTP is the Last Traded Price of an asset traded on NSE.|`298.7` (Stock is trading at this price)|
|5|**Volume**|Volume shows the relative volume of the recent candle with respect to 20 period MA of Volume. It could be `Unknown` for newly listed stocks.|if 20MA(Volume) is 1M and todays Volume is 2.8M, then `Volume = 2.8x`|
|6|**MA-Signal**|It describes the price trend of an asset by analyzing various 50-200 MA/EMA crossover strategies.|`200MA-Support`,`BullCross-50MA` etc|
|7|**RSI**|For the momentum traders, it describes 14-period RSI for quick decision-making about their trading plans|`0 to 100`|
|8|**Trend**|By using advanced algorithms, the average trendlines are computed for `N` days and their strength is displayed depending on the steepness of the trendlines. (This does NOT show any trendline on a chart, it is calculated internally)|`Strong Up`, `Weak Down` etc.|
|9|**Pattern**|If the chart or the candle itself forming any important pattern in the recent timeframe or as per the selected screening option, various important patterns will be indicated here.|`Momentum Gainer`, `Inside Bar (N)`,`Bullish Engulfing` etc.|

## Hack it your way

Feel free to Edit the parameters in the `screenipy.ini` file which will be generated by the application.

```ini
[config]
period = 300d
daystolookback = 30
duration = 1d
minprice = 30
maxprice = 10000
volumeratio = 2
consolidationpercentage = 10
shuffle = y
cachestockdata = y
onlystagetwostocks = y
useema = n
```

Try to tweak these parameters as per your trading styles. For example, If you're comfortable with weekly charts, make `duration=5d` and so on.

## Installation Guide

### YouTube Video of Detailed Installation Guide

[![YouTube Video Views](https://img.shields.io/youtube/views/2HMN0ac4H20?style=for-the-badge&logo=youtube)](https://youtu.be/2HMN0ac4H20)

[![Screeni-py - Detailed Installation Guide](https://markdown-videos-api.jorgenkh.no/url?url=https%3A%2F%2Fyoutu.be%2F2HMN0ac4H20)](https://youtu.be/2HMN0ac4H20)

![Windows](https://img.shields.io/badge/Windows-0078D6?style=for-the-badge&logo=windows&logoColor=white) ![Linux](https://img.shields.io/badge/Linux-FCC624?style=for-the-badge&logo=linux&logoColor=black) ![Mac OS](https://img.shields.io/badge/mac%20os-D3D3D3?style=for-the-badge&logo=apple&logoColor=000000) ![Docker](https://img.shields.io/badge/docker-%230db7ed.svg?style=for-the-badge&logo=docker&logoColor=white)

### Why we shifted to Docker from the Good old EXEs?

| Executable/Binary File | Docker |
| :-- | :-- |
| [![GitHub Downloads](https://img.shields.io/github/downloads/pranjal-joshi/Screeni-py/total?color=Green&label=Downloads&style=for-the-badge)](#) | ![Docker Pulls](https://img.shields.io/docker/pulls/joshipranjal/screeni-py?style=for-the-badge&logo=docker) |
| Download Directly from the [Release](https://github.com/pranjal-joshi/Screeni-py/releases/latest) page (DEPRECATED) | Need to Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) ⚠️|
| May take a long time to open the app | Loads quickly |
| Slower screening | Performance boosted as per your CPU capabilities |
| You may face errors/warnings due to different CPU arch of your system ⚠️ | Compatible with all x86_64/amd64/arm64 CPUs irrespective of OS (including Mac M1/M2) |
| Works only with Windows 10/11 ⚠️ | Works with older versions of Windows as well |
| Different file for each OS | Same container is compatible with everyone |
| Antivirus may block this as untrusted file ⚠️ | No issues with Antivirus |
| Need to download new file for every update | Updates quickly with minimal downloading |
| No need of commands/technical knowledge | Very basic command execution skills may be required |
| Incompatible with Vector Database ⚠️ | Compatible with all Python libraries |

### How to set up and use Screeni-py with Docker?

1. Download and Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) with default settings
2. If you are using Windows, update WSL (Windows subsystem for linux) by running `wsl --update` command in the command prompt
3. Restart your computer after installation
4. Open Docker Desktop and keep it as it is
5. Open Command Prompt (Windows) or Terminal (Mac/Linux) and run command `docker pull joshipranjal/screeni-py:latest`
6. Once installed, always start screenipy by running this command:

    ```bash
    docker run -p 8501:8501 -p 8000:8000 joshipranjal/screeni-py:latest

    OR

    docker run -it --entrypoint /bin/bash joshipranjal/screeni-py:latest -c "run_screenipy.sh --cli"
    ```

Check out this [YouTube Video](https://youtu.be/2HMN0ac4H20) for a detailed installation guide.

## Contributing

* Please feel free to Suggest improvements/report bugs by creating an issue.
* Please follow the [Guidelines for Contributing](https://github.com/pranjal-joshi/Screeni-py/blob/new-features/CONTRIBUTING.md) while making a Pull Request.

## Disclaimer

* DO NOT use the result provided by the software 'solely' to make your trading decisions.
* Always backtest and analyze the stocks manually before you trade.
* The Author and the software will not be held liable for your losses.
