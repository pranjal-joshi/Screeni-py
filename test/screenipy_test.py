'''
 *  Project             :   Screenipy
 *  Author              :   Pranjal Joshi
 *  Created             :   29/04/2021
 *  Description         :   Automated Test Script for the classic Screenipy

 The screens run on saved, made-up prices (saved_prices.py), so they are quick, do not depend on the
 day's market, and check which stock is found. The tests at the end use live sources.
'''


import datetime
import os
import re
import sys
import threading

import pytest
import requests
from saved_prices import SavedFetcher

sys.path.append(os.path.abspath('../src'))
import classes.ConfigManager as ConfigManager
import classes.Fetcher as Fetcher
import screenipy
from classes.Changelog import VERSION, changelog
from classes.ParallelProcessing import StockConsumer
from classes.Utility import tools as Utility
from momentum.data import DataError, nse_get


class ThreadConsumer(StockConsumer):
    """The same worker without the seconds it takes to start a process."""

    def start(self):
        threading.Thread(target=self.run, daemon=True).start()

    def terminate(self):
        pass


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch, mocker):
    """The screener writes its config, results and database to the current folder."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv('SCREENIPY_GUI', raising=False)
    screenipy.configManager.setConfig(ConfigManager.parser, default=True, showFileCreatedText=False)
    config = tmp_path / 'screenipy.ini'
    config.write_text(re.sub('onlystagetwostocks *= *y', 'onlystagetwostocks = n', config.read_text(), flags=re.I))
    mocker.patch('multiprocessing.cpu_count', return_value=2)       # a few stocks need no more workers


@pytest.fixture
def screen(mocker):
    """Run one screen over the given stocks and return the names found."""
    def run(stocks, inputs=(), typed=None, processes=False):
        if not processes:
            mocker.patch.object(screenipy, 'StockConsumer', ThreadConsumer)
        mocker.patch.object(screenipy, 'fetcher', SavedFetcher(stocks))
        mocker.patch.object(screenipy, 'stockDict', None)
        save = mocker.patch.object(Utility, 'setLastScreenedResults')
        if typed is None:
            mocker.patch('builtins.input', return_value='n')
        else:
            mocker.patch('builtins.input', side_effect=[*typed, 'n', 'n'])
        screenipy.main(testing=True, execute_inputs=list(inputs))
        return list(save.call_args_list[-1].args[0].index)
    return run


def parse_version(v):
    return tuple(int(x) for x in v.lstrip('v').split('.'))


def test_generate_default_config(tmp_path, mocker):
    mocker.patch('builtins.input', return_value='')
    (tmp_path / 'screenipy.ini').unlink()
    with pytest.raises(SystemExit):
        screenipy.configManager.setConfig(ConfigManager.parser, default=True)
    screenipy.configManager.getConfig(ConfigManager.parser)
    assert screenipy.configManager.period == '300d' and screenipy.configManager.consolidationPercentage == 10


# Each expected stock comes last, so every stock before it was screened and turned down.
@pytest.mark.parametrize('stocks, inputs', [
    (['RALLY', 'SLIDE', 'BREAKOUT'], [5, 1, '']),
    (['QUIET', 'RALLY', 'SLIDE', 'BREAKOUT'], [5, 2, '']),
    (['RALLY', 'SLIDE', 'QUIET'], [5, 3, '']),
    (['RALLY', 'BREAKOUT', 'QUIET'], [5, 4, 30]),
    (['QUIET', 'SLIDE', 'RALLY'], [5, 5, 75, 100]),
    (['RALLY', 'QUIET', 'SLIDE'], [5, 5, 0, 25]),
    (['SLIDE', 'BREAKOUT'], [5, 6, 1, '']),
    (['RALLY', 'SLIDE', 'INSIDE'], [5, 7, 1, 7]),
], ids=['full', 'breakout', 'consolidating', 'lowest-volume', 'rsi-high', 'rsi-low', 'reversal', 'inside-bar'])
def test_screen_finds_the_right_stock(screen, stocks, inputs):
    assert screen(stocks, inputs) == [stocks[-1]]
    assert screen(stocks[:-1], inputs) == []


def test_menu_choices_and_real_worker_processes(screen):
    assert screen(['QUIET', 'BREAKOUT'], typed=['5', '2'], processes=True) == ['BREAKOUT']


@pytest.mark.parametrize('letter', ['N', 's', 'x'])
def test_removed_and_unknown_letters_are_refused(mocker, capsys, letter):
    mocker.patch('screenipy.sleep')
    mocker.patch('builtins.input', side_effect=[letter, '5', '2'])
    assert screenipy.initExecution() == (5, 2)
    assert 'enter a valid numeric option' in capsys.readouterr().out


def test_removed_reversal_is_refused_and_the_rest_keep_their_numbers(mocker):
    answers = {'7': (None, None), '1': (1, None), '8': (8, 9)}
    for typed, expected in answers.items():
        mocker.patch('builtins.input', return_value=typed)
        assert Utility.promptReversalScreening() == expected


def test_stock_without_prices_is_named(screen, capsys):
    assert screen(['MISSING', 'BREAKOUT'], [5, 2, '']) == ['BREAKOUT']
    assert 'Not screened, no price data: MISSING' in capsys.readouterr().out


def test_exit_option(mocker):
    mocker.patch('builtins.input', side_effect=['5', '12', ''])
    with pytest.raises(SystemExit):
        screenipy.main(testing=True)


def test_changelog_starts_with_this_version():
    assert f'[{VERSION}]' in changelog.split('\n\n')[0]


# -- live: these fail when a data source changes, or when the version still needs a bump

def test_if_release_version_increamented():
    release = requests.get('https://api.github.com/repos/pranjal-joshi/Screeni-py/releases/latest', timeout=20)
    if release.status_code in (403, 429):
        pytest.skip('GitHub API rate limit')
    assert parse_version(VERSION) > parse_version(release.json()['tag_name'])


def test_live_nse_list():
    try:
        nse_get('/content/indices/ind_nifty50list.csv')
    except DataError as error:
        # NSE turns GitHub's servers away; anywhere else this is a real failure
        if os.environ.get('GITHUB_ACTIONS') and 'HTTP 403' in str(error):
            pytest.skip(str(error))
        raise
    codes = Fetcher.tools(screenipy.configManager).fetchStockCodes(1)
    assert len(codes) >= 48 and 'RELIANCE' in codes


def test_live_yahoo_prices():
    data, _ = Fetcher.tools(screenipy.configManager).fetchStockData(
        'SBIN', '300d', '1d', None, None, None, 1, backtestDate=datetime.date.today())
    assert len(data) > 280 and {'Open', 'High', 'Low', 'Close', 'Volume'} <= set(data.columns)
