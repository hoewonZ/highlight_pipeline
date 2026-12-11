"""Global player and expression defaults shared by the desktop tools."""
from pathlib import Path
import re

from pipeline.common import read_json, write_json


SETTINGS_PATH = Path(__file__).resolve().parents[1] / '.player_settings.json'


def _validate(document):
    if not isinstance(document, dict):
        raise ValueError('全局玩家配置格式无效')
    directory = document.get('expression_directory', '')
    players = document.get('players', [])
    if not isinstance(directory, str) or not isinstance(players, list):
        raise ValueError('全局玩家配置格式无效')
    names = set()
    result = []
    for player in players:
        if (not isinstance(player, dict) or not isinstance(player.get('name'), str)
                or not isinstance(player.get('color'), str)
                or not isinstance(player.get('expression_directory', ''), str)):
            raise ValueError('全局玩家配置格式无效')
        name = player['name'].strip()
        color = player['color'].strip().lower()
        path = player.get('expression_directory', '').strip()
        if not name or len(name) > 80 or name in names:
            raise ValueError('玩家名称必须为 1–80 个字符且不能重复')
        if not re.fullmatch(r'#[0-9a-f]{6}', color):
            raise ValueError('请使用六位十六进制颜色，例如 #185fa5')
        names.add(name)
        result.append(dict(name=name, color=color, expression_directory=path))
    return dict(expression_directory=directory.strip(), players=result)


def load_player_settings():
    try:
        return _validate(read_json(SETTINGS_PATH, encoding='utf-8-sig'))
    except FileNotFoundError:
        return {'expression_directory': '', 'players': []}


def save_player_settings(document, *, expected=None):
    def absolute(path):
        return str(Path(path).expanduser().resolve()) if path else ''

    document = _validate(document)
    document['expression_directory'] = absolute(document['expression_directory'])
    for player in document['players']:
        player['expression_directory'] = absolute(player['expression_directory'])
    if expected is not None and load_player_settings() != expected:
        raise ValueError('全局玩家配置已在其他窗口修改，请重新打开配置窗口后再保存')
    write_json(SETTINGS_PATH, document)


def expression_directory(settings, player_name):
    player = next((p for p in settings['players'] if p['name'] == player_name), {})
    return player.get('expression_directory') or settings['expression_directory']
