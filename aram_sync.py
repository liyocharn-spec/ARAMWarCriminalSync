#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ARAM 海克斯大亂鬥 LCU 唯讀同步程式。

安全設計（請勿放寬）：
- 只對本機 127.0.0.1 的 League Client (LCU) 發出 GET 請求，端點有白名單。
- 不讀取遊戲記憶體、不注入、不自動操作客戶端；對戰進行中直接跳過本輪。
- LCU 連線密碼只存在記憶體，絕不寫入 log、JSON 或設定檔。
- 輸出 JSON 只保留白名單欄位，不原樣複製原始回應，
  puuid / summonerId / accountId / 聊天憑證等一律不輸出。
- 不計算海克斯勝率。

僅使用 Python 標準函式庫（>= 3.10）。
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sqlite3
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

VERSION = "1.0.0"
SCHEMA_VERSION = 1
SCRIPT_DIR = Path(__file__).resolve().parent

MAYHEM_QUEUE_ID = 2400
MAYHEM_GAME_MODE = "KIWI"

# ---------------------------------------------------------------------------
# LCU 端點白名單：只有這些 GET 路徑可以被呼叫，新增端點前請先想清楚。
# ---------------------------------------------------------------------------
ALLOWED_EXACT_PATHS = {
    "/lol-summoner/v1/current-summoner",
    "/lol-gameflow/v1/gameflow-phase",
    "/lol-match-history/v1/products/lol/current-summoner/matches",
    "/lol-game-data/assets/v1/cherry-augments.json",
    "/lol-game-data/assets/v1/champion-summary.json",
    "/lol-game-data/assets/v1/items.json",
}
ALLOWED_GAME_DETAIL_RE = re.compile(r"^/lol-match-history/v1/games/\d+$")

# stats 白名單：存在才輸出，其餘欄位一律丟棄。
STAT_WHITELIST = [
    # KDA 與多殺
    "kills", "deaths", "assists", "largestKillingSpree", "largestMultiKill",
    "killingSprees", "doubleKills", "tripleKills", "quadraKills",
    "pentaKills", "unrealKills",
    # 傷害
    "totalDamageDealtToChampions", "totalDamageDealt", "physicalDamageDealtToChampions",
    "magicDamageDealtToChampions", "trueDamageDealtToChampions",
    "largestCriticalStrike",
    # 承傷 / 治療 / 護盾 / 自我減傷
    "totalDamageTaken", "physicalDamageTaken", "magicalDamageTaken",
    "trueDamageTaken", "totalHeal", "totalHealsOnTeammates",
    "totalDamageShieldedOnTeammates", "damageSelfMitigated",
    "totalUnitsHealed",
    # 經濟 / 等級 / 裝備
    "goldEarned", "goldSpent", "champLevel",
    "item0", "item1", "item2", "item3", "item4", "item5", "item6",
    # 視野 / CC
    "visionScore", "wardsPlaced", "wardsKilled", "visionWardsBoughtInGame",
    "totalTimeCrowdControlDealt", "timeCCingOthers",
    # 目標 / 推塔 / 補刀
    "damageDealtToObjectives", "damageDealtToTurrets", "turretKills",
    "inhibitorKills", "totalMinionsKilled", "neutralMinionsKilled",
    "neutralMinionsKilledTeamJungle", "neutralMinionsKilledEnemyJungle",
    # 存活 / 死亡時間 / 首殺
    "longestTimeSpentLiving", "totalTimeSpentDead", "firstBloodKill",
    "firstBloodAssist", "firstTowerKill", "firstTowerAssist",
    # 異常狀態
    "win", "gameEndedInEarlySurrender", "gameEndedInSurrender",
    "causedEarlySurrender", "earlySurrenderAccomplice",
]

DEFAULT_CONFIG = {
    "expected_riot_id": "Tehsiu#5487",
    "output_dir": "",
    "lol_install_dir": "",
    "lookback_days": 14,
    "max_scan_matches": 300,
    "worker_url": "",
    "worker_key": "",
}

# 常見 LoL 安裝目錄候選（多磁碟）。
LOL_DIR_CANDIDATES = [
    r"C:\Riot Games\League of Legends",
    r"D:\Riot Games\League of Legends",
    r"E:\Riot Games\League of Legends",
    r"F:\Riot Games\League of Legends",
    r"C:\Program Files\Riot Games\League of Legends",
    r"C:\Program Files (x86)\Riot Games\League of Legends",
    r"C:\Garena\Games\32771\League of Legends",
    r"D:\Garena\Games\32771\League of Legends",
]


class SyncError(Exception):
    """帶錯誤代碼的同步錯誤；訊息不得包含憑證。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def atomic_write_text(path: Path, text: str) -> None:
    """先寫暫存檔再 os.replace，避免同步到寫一半的檔案。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def atomic_write_json(path: Path, data: Any) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def log_line(message: str, log_path: Optional[Path] = None) -> None:
    """寫本機 log（簡單輪替）；呼叫端不得把憑證或原始回應傳進來。"""
    line = f"[{now_iso()}] {message}"
    try:
        print(line, flush=True)
    except Exception:
        pass
    if log_path is None:
        log_path = SCRIPT_DIR / "sync.log"
    try:
        if log_path.exists() and log_path.stat().st_size > 512 * 1024:
            rotated = log_path.with_name(log_path.name + ".1")
            try:
                os.replace(log_path, rotated)
            except OSError:
                pass
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def load_config(config_path: Path) -> dict:
    config = dict(DEFAULT_CONFIG)
    if config_path.exists():
        try:
            raw = json.loads(config_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SyncError("config_invalid",
                            f"設定檔讀取失敗（{config_path.name}）：{exc}。"
                            "請檢查 JSON 格式，或重新執行 install.ps1。")
        if isinstance(raw, dict):
            config.update({k: v for k, v in raw.items() if k in DEFAULT_CONFIG})
    return config


def resolve_output_dir(config: dict, override: Optional[str]) -> Path:
    chosen = override or config.get("output_dir") or ""
    if chosen:
        return Path(chosen).expanduser()
    return SCRIPT_DIR / "output"


# ---------------------------------------------------------------------------
# LCU 憑證取得（只進記憶體）
# ---------------------------------------------------------------------------

def parse_lockfile(text: str) -> Optional[tuple[int, str]]:
    """解析 lockfile：LeagueClient:<pid>:<port>:<password>:https"""
    parts = text.strip().split(":")
    if len(parts) < 5:
        return None
    try:
        port = int(parts[2])
    except ValueError:
        return None
    password = parts[3]
    if not (1 <= port <= 65535) or not password:
        return None
    return port, password


def find_lockfile(config: dict, lol_dir_override: Optional[str]) -> Optional[Path]:
    candidates: list[Path] = []
    for raw in (lol_dir_override, config.get("lol_install_dir")):
        if raw:
            candidates.append(Path(raw).expanduser())
    candidates.extend(Path(p) for p in LOL_DIR_CANDIDATES)
    seen: set[str] = set()
    for folder in candidates:
        key = str(folder).lower()
        if key in seen:
            continue
        seen.add(key)
        lockfile = folder / "lockfile"
        try:
            if lockfile.is_file():
                return lockfile
        except OSError:
            continue
    return None


def credentials_from_process() -> Optional[tuple[int, str]]:
    """備援：用 PowerShell 查 LeagueClientUx.exe 命令列（僅 Windows）。"""
    if os.name != "nt":
        return None
    script = (
        "Get-CimInstance Win32_Process -Filter \"Name='LeagueClientUx.exe'\" "
        "| Select-Object -First 1 -ExpandProperty CommandLine"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    cmdline = result.stdout or ""
    port_match = re.search(r"--app-port=(\d+)", cmdline)
    token_match = re.search(r"--remoting-auth-token=([^\s\"]+)", cmdline)
    if not port_match or not token_match:
        return None
    return int(port_match.group(1)), token_match.group(1)


def get_credentials(config: dict, lol_dir_override: Optional[str]
                    ) -> Optional[tuple[int, str]]:
    lockfile = find_lockfile(config, lol_dir_override)
    if lockfile is not None:
        try:
            parsed = parse_lockfile(lockfile.read_text(encoding="utf-8",
                                                       errors="ignore"))
        except OSError:
            parsed = None
        if parsed is not None:
            return parsed
    return credentials_from_process()


# ---------------------------------------------------------------------------
# LCU client（唯讀、白名單、僅 loopback）
# ---------------------------------------------------------------------------

def is_allowed_path(path: str) -> bool:
    return path in ALLOWED_EXACT_PATHS or bool(ALLOWED_GAME_DETAIL_RE.match(path))


class LCUClient:
    def __init__(self, port: int, password: str, timeout: float = 10.0,
                 opener: Optional[Callable[..., Any]] = None):
        self._base = f"https://127.0.0.1:{port}"
        token = base64.b64encode(f"riot:{password}".encode()).decode()
        self._auth_header = f"Basic {token}"
        self._timeout = timeout
        self._opener = opener or urllib.request.urlopen
        # 自簽憑證僅對 loopback 放行：本 client 固定連 127.0.0.1。
        self._ssl_context = ssl._create_unverified_context()

    def get_json(self, path: str, params: Optional[dict] = None) -> Any:
        if not is_allowed_path(path):
            raise SyncError("endpoint_not_allowed",
                            f"端點不在白名單內，已拒絕呼叫：{path}")
        url = self._base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        request = urllib.request.Request(
            url, method="GET",
            headers={"Authorization": self._auth_header,
                     "Accept": "application/json"},
        )
        last_error: Optional[Exception] = None
        for attempt in range(3):
            try:
                with self._opener(request, timeout=self._timeout,
                                  context=self._ssl_context) as response:
                    body = response.read()
                return json.loads(body.decode("utf-8"))
            except urllib.error.HTTPError as exc:
                # 4xx 不重試（例如資產不存在），直接回報代碼。
                raise SyncError(f"http_{exc.code}",
                                f"LCU 回應 HTTP {exc.code}（{path}）。")
            except (urllib.error.URLError, TimeoutError, OSError,
                    json.JSONDecodeError) as exc:
                last_error = exc
                if attempt < 2:
                    time.sleep(0.5 * (attempt + 1))
        raise SyncError("lcu_unreachable",
                        f"無法連線本機 LoL 客戶端（{path}）：{last_error}。"
                        "請確認客戶端已開啟並登入。")


# ---------------------------------------------------------------------------
# 名稱對照（容忍多種資產形狀；對不到就 name=None，不猜測）
# ---------------------------------------------------------------------------

def _asset_entries(data: Any) -> list[tuple[Any, dict]]:
    """把 list / dict 形狀的資產攤平成 (id, entry) 清單。"""
    entries: list[tuple[Any, dict]] = []
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                entries.append((item.get("id"), item))
    elif isinstance(data, dict):
        # 常見包裝：{"data": {...}} 或 {"data": [...]}
        inner = data.get("data")
        if isinstance(inner, (list, dict)) and inner is not data:
            return _asset_entries(inner)
        for key, value in data.items():
            if isinstance(value, dict):
                entries.append((value.get("id", key), value))
    return entries


def _entry_name(entry: dict) -> Optional[str]:
    for field in ("nameTra", "name", "displayName", "title"):
        value = entry.get(field)
        if isinstance(value, str) and value.strip():
            return value
    return None


def build_name_map(data: Any) -> dict[int, str]:
    result: dict[int, str] = {}
    for raw_id, entry in _asset_entries(data):
        try:
            entry_id = int(raw_id)
        except (TypeError, ValueError):
            continue
        name = _entry_name(entry)
        if name:
            result[entry_id] = name
    return result


def build_augment_map(data: Any) -> dict[int, dict]:
    """海克斯對照：id -> {name, rarity}。"""
    result: dict[int, dict] = {}
    for raw_id, entry in _asset_entries(data):
        try:
            entry_id = int(raw_id)
        except (TypeError, ValueError):
            continue
        rarity = None
        for field in ("rarity", "rarityName", "tier"):
            value = entry.get(field)
            if isinstance(value, (str, int)) and str(value).strip():
                rarity = value
                break
        result[entry_id] = {"name": _entry_name(entry), "rarity": rarity}
    return result


class NameMaps:
    def __init__(self, champions=None, items=None, augments=None):
        self.champions: dict[int, str] = champions or {}
        self.items: dict[int, str] = items or {}
        self.augments: dict[int, dict] = augments or {}

    def counts(self) -> dict:
        return {"champions": len(self.champions), "items": len(self.items),
                "augments": len(self.augments)}


def fetch_name_maps(client: Any) -> NameMaps:
    """抓名稱對照資產；任一失敗就降級（只給 ID），不中斷同步。"""
    maps = NameMaps()
    try:
        maps.augments = build_augment_map(
            client.get_json("/lol-game-data/assets/v1/cherry-augments.json"))
    except Exception:
        pass
    try:
        maps.champions = build_name_map(
            client.get_json("/lol-game-data/assets/v1/champion-summary.json"))
    except Exception:
        pass
    try:
        maps.items = build_name_map(
            client.get_json("/lol-game-data/assets/v1/items.json"))
    except Exception:
        pass
    return maps


# ---------------------------------------------------------------------------
# 對局轉換（去敏、白名單欄位）
# ---------------------------------------------------------------------------

def is_mayhem(game: dict) -> bool:
    queue_id = game.get("queueId")
    if queue_id is not None:
        try:
            return int(queue_id) == MAYHEM_QUEUE_ID
        except (TypeError, ValueError):
            return False
    return str(game.get("gameMode", "")).upper() == MAYHEM_GAME_MODE


def extract_augments(participant: dict, augment_map: dict) -> list[dict]:
    """遞迴找 playerAugment1-6（可能在 participant 層或 stats 層）。"""
    found: dict[int, int] = {}

    def visit(node: Any) -> None:
        if isinstance(node, dict):
            for slot in range(1, 7):
                if slot in found:
                    continue
                value = node.get(f"playerAugment{slot}")
                if isinstance(value, int) and value > 0:
                    found[slot] = value
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)

    visit(participant)
    augments = []
    for slot in sorted(found):
        augment_id = found[slot]
        info = augment_map.get(augment_id, {})
        augments.append({
            "slot": slot,
            "id": augment_id,
            "name": info.get("name"),
            "rarity": info.get("rarity"),
        })
    return augments


def _team_win(raw: Any) -> Optional[bool]:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        lowered = raw.strip().lower()
        if lowered in ("win", "true"):
            return True
        if lowered in ("fail", "lose", "loss", "false"):
            return False
    return None


def transform_game(raw: dict, maps: NameMaps) -> dict:
    """把 LCU 原始對局轉成去敏輸出；絕不複製識別/敏感欄位。"""
    participants_raw = raw.get("participants") or []
    identities_raw = raw.get("participantIdentities") or []

    riot_ids: dict[Any, Optional[str]] = {}
    for identity in identities_raw:
        if not isinstance(identity, dict):
            continue
        player = identity.get("player") or {}
        game_name = player.get("gameName")
        tag_line = player.get("tagLine")
        riot_id = None
        if isinstance(game_name, str) and game_name:
            riot_id = f"{game_name}#{tag_line}" if tag_line else game_name
        riot_ids[identity.get("participantId")] = riot_id

    abnormal_reasons: list[str] = []
    end_result = raw.get("endOfGameResult")
    if end_result is not None and end_result != "GameComplete":
        abnormal_reasons.append(f"endOfGameResult={end_result}")
    if len(participants_raw) != 10:
        abnormal_reasons.append(f"participants={len(participants_raw)}")

    creation_ms = raw.get("gameCreation")
    duration_sec = raw.get("gameDuration")
    end_ms = None
    if isinstance(creation_ms, (int, float)) and isinstance(duration_sec, (int, float)):
        end_ms = int(creation_ms + duration_sec * 1000)

    teams = []
    for team in raw.get("teams") or []:
        if isinstance(team, dict):
            teams.append({"team_id": team.get("teamId"),
                          "win": _team_win(team.get("win"))})

    participants = []
    for participant in participants_raw:
        if not isinstance(participant, dict):
            continue
        stats_raw = participant.get("stats") or {}
        stats: dict[str, Any] = {}
        for key in STAT_WHITELIST:
            if key in stats_raw and isinstance(stats_raw[key], (int, float, bool)):
                stats[key] = stats_raw[key]
        item_names = []
        for slot in range(7):
            item_id = stats.get(f"item{slot}")
            item_names.append(maps.items.get(item_id) if isinstance(item_id, int) else None)
        if any(name is not None for name in item_names):
            stats["item_names"] = item_names

        champion_id = participant.get("championId")
        participants.append({
            "participant_id": participant.get("participantId"),
            "team_id": participant.get("teamId"),
            "riot_id": riot_ids.get(participant.get("participantId")),
            "champion_id": champion_id,
            "champion_name": maps.champions.get(champion_id)
            if isinstance(champion_id, int) else None,
            "spell1_id": participant.get("spell1Id"),
            "spell2_id": participant.get("spell2Id"),
            "augments": extract_augments(participant, maps.augments),
            "stats": stats,
        })

    return {
        "schema_version": SCHEMA_VERSION,
        "game_id": raw.get("gameId"),
        "queue_id": raw.get("queueId"),
        "game_mode": raw.get("gameMode"),
        "map_id": raw.get("mapId"),
        "game_creation_ms": creation_ms,
        "game_duration_sec": duration_sec,
        "game_end_ms": end_ms,
        "game_version": raw.get("gameVersion"),
        "end_of_game_result": end_result,
        "abnormal": bool(abnormal_reasons),
        "abnormal_reasons": abnormal_reasons,
        "teams": teams,
        "participants": participants,
    }


# ---------------------------------------------------------------------------
# 本機狀態（SQLite 去重）與心跳
# ---------------------------------------------------------------------------

class StateStore:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._conn = sqlite3.connect(str(db_path))
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS exported ("
            "game_id INTEGER PRIMARY KEY, exported_at TEXT NOT NULL)")
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS meta ("
            "key TEXT PRIMARY KEY, value TEXT)")
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def is_exported(self, game_id: int) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM exported WHERE game_id = ?", (game_id,)).fetchone()
        return row is not None

    def mark_exported(self, game_id: int) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO exported (game_id, exported_at) VALUES (?, ?)",
            (game_id, now_iso()))
        self._conn.commit()

    def exported_total(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) FROM exported").fetchone()
        return int(row[0]) if row else 0

    def get_meta(self, key: str) -> Optional[str]:
        row = self._conn.execute(
            "SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
            (key, value))
        self._conn.commit()


def write_heartbeat(output_dir: Path, status: str, client_online: bool,
                    last_match_end_ms: Optional[int] = None,
                    exported_total: int = 0,
                    error_code: Optional[str] = None) -> None:
    heartbeat = {
        "version": VERSION,
        "last_run_iso": now_iso(),
        "status": status,
        "client_online": client_online,
        "last_match_end_ms": last_match_end_ms,
        "exported_total": exported_total,
        "error_code": error_code,
    }
    try:
        atomic_write_json(output_dir / "heartbeat.json", heartbeat)
    except OSError:
        pass


def phase_is_in_progress(phase: Any) -> bool:
    if isinstance(phase, str):
        return phase == "InProgress"
    if isinstance(phase, dict):
        return phase.get("phase") == "InProgress" or phase.get("name") == "InProgress"
    return False


def summoner_riot_id(summoner: dict) -> Optional[str]:
    game_name = summoner.get("gameName") or summoner.get("displayName")
    tag_line = summoner.get("tagLine")
    if isinstance(game_name, str) and game_name:
        return f"{game_name}#{tag_line}" if tag_line else game_name
    return None


def list_matches_page(client: Any, beg: int, end: int) -> list[dict]:
    data = client.get_json(
        "/lol-match-history/v1/products/lol/current-summoner/matches",
        params={"begIndex": beg, "endIndex": end})
    games: Any = []
    if isinstance(data, dict):
        games = (data.get("games") or {}).get("games") if isinstance(
            data.get("games"), dict) else data.get("games")
        if games is None:
            games = data.get("matches") or []
    elif isinstance(data, list):
        games = data
    return [g for g in games if isinstance(g, dict)] if isinstance(games, list) else []


# ---------------------------------------------------------------------------
# 同步主流程
# ---------------------------------------------------------------------------

def sync_once(config: dict, output_dir: Path, client: Any = None,
              lol_dir_override: Optional[str] = None,
              dry_run: bool = False, reexport: bool = False,
              now_ms: Optional[int] = None,
              state_path: Optional[Path] = None) -> dict:
    """執行一輪同步，回傳摘要 dict（不含憑證）。"""
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    output_dir.mkdir(parents=True, exist_ok=True)
    state = StateStore(state_path or (SCRIPT_DIR / "state.db"))
    result = {"status": "error", "exported_new": 0, "scanned": 0,
              "mayhem_found": 0, "error_code": None}
    last_match_end_ms: Optional[int] = None
    try:
        if client is None:
            credentials = get_credentials(config, lol_dir_override)
            if credentials is None:
                result.update(status="client_offline",
                              error_code="client_offline")
                write_heartbeat(output_dir, "client_offline", False,
                                exported_total=state.exported_total(),
                                error_code="client_offline")
                log_line("找不到 LoL 客戶端（未開啟或未登入），本輪跳過。"
                         "請開啟客戶端後會自動補抓。")
                return result
            client = LCUClient(credentials[0], credentials[1])

        # 對戰進行中：不讀任何對局資料，直接跳過本輪。
        try:
            phase = client.get_json("/lol-gameflow/v1/gameflow-phase")
        except SyncError:
            phase = None
        if phase_is_in_progress(phase):
            result.update(status="in_game_skipped")
            write_heartbeat(output_dir, "in_game_skipped", True,
                            exported_total=state.exported_total())
            log_line("對戰進行中，依設計跳過本輪（不讀取對戰資訊）。")
            return result

        summoner = client.get_json("/lol-summoner/v1/current-summoner")
        actual_id = summoner_riot_id(summoner if isinstance(summoner, dict) else {})
        expected_id = str(config.get("expected_riot_id") or "")
        if expected_id and (actual_id or "").lower() != expected_id.lower():
            result.update(status="account_mismatch",
                          error_code="account_mismatch")
            write_heartbeat(output_dir, "account_mismatch", True,
                            exported_total=state.exported_total(),
                            error_code="account_mismatch")
            log_line(f"目前登入帳號與設定不符（預期 {expected_id}），"
                     "本輪不抓對局。請確認登入的是正確帳號，"
                     "或修改 config.json 的 expected_riot_id。")
            return result

        maps = fetch_name_maps(client)
        lookback_days = int(config.get("lookback_days") or 14)
        max_scan = int(config.get("max_scan_matches") or 300)
        cutoff_ms = now_ms - lookback_days * 24 * 60 * 60 * 1000
        initial_done = state.get_meta("initial_scan_done") == "1"

        seen_this_run: set[int] = set()
        beg = 0
        page_size = 21  # begIndex=0, endIndex=20（含端點共 21 場）
        reached_limit = False
        while result["scanned"] < max_scan:
            page = list_matches_page(client, beg, beg + page_size - 1)
            if not page:
                break
            page_ids = [g.get("gameId") for g in page
                        if isinstance(g.get("gameId"), int)]
            if page_ids and all(gid in seen_this_run for gid in page_ids):
                break  # 分頁重複，沒有新對局
            new_mayhem_in_page = 0
            oldest_creation: Optional[int] = None
            for game in page:
                if result["scanned"] >= max_scan:
                    reached_limit = True
                    break
                game_id = game.get("gameId")
                if not isinstance(game_id, int) or game_id in seen_this_run:
                    continue
                seen_this_run.add(game_id)
                result["scanned"] += 1
                creation = game.get("gameCreation")
                if isinstance(creation, (int, float)):
                    oldest_creation = int(creation)
                    if creation < cutoff_ms:
                        continue
                if not is_mayhem(game):
                    continue
                result["mayhem_found"] += 1
                if state.is_exported(game_id) and not reexport:
                    continue
                new_mayhem_in_page += 1
                detail = client.get_json(
                    f"/lol-match-history/v1/games/{game_id}")
                if not isinstance(detail, dict):
                    continue
                # 詳情可能缺 queueId/gameMode 時，以列表資訊補齊判斷欄位。
                for key in ("queueId", "gameMode", "mapId", "gameCreation",
                            "gameDuration", "gameVersion", "endOfGameResult"):
                    if detail.get(key) is None and game.get(key) is not None:
                        detail[key] = game[key]
                if detail.get("gameId") is None:
                    detail["gameId"] = game_id
                transformed = transform_game(detail, maps)
                if transformed["game_end_ms"] is not None:
                    last_match_end_ms = max(last_match_end_ms or 0,
                                            transformed["game_end_ms"])
                if not dry_run:
                    atomic_write_json(
                        output_dir / "matches" / f"match-{game_id}.json",
                        transformed)
                    state.mark_exported(game_id)
                    upload_to_worker(config, transformed)
                result["exported_new"] += 1
            if oldest_creation is not None and oldest_creation < cutoff_ms:
                break
            # 已完成過首次全掃描後，整頁沒有新海克斯大亂鬥即可停。
            if initial_done and new_mayhem_in_page == 0 and not reexport:
                break
            beg += page_size

        if not dry_run and not reached_limit:
            state.set_meta("initial_scan_done", "1")
            state.set_meta("last_success_iso", now_iso())
        result.update(status="ok")
        write_heartbeat(output_dir, "ok", True,
                        last_match_end_ms=last_match_end_ms,
                        exported_total=state.exported_total())
        log_line(f"同步完成：掃描 {result['scanned']} 場、"
                 f"海克斯大亂鬥 {result['mayhem_found']} 場、"
                 f"新匯出 {result['exported_new']} 場"
                 f"{'（dry-run，未寫入）' if dry_run else ''}。")
        return result
    except SyncError as exc:
        result.update(status="error", error_code=exc.code)
        write_heartbeat(output_dir, "error", True,
                        exported_total=state.exported_total(),
                        error_code=exc.code)
        log_line(f"同步失敗（{exc.code}）：{exc.message}")
        return result
    except Exception as exc:  # 最後防線：心跳要留下錯誤代碼供雲端分辨
        result.update(status="error", error_code="unexpected")
        write_heartbeat(output_dir, "error", True,
                        exported_total=state.exported_total(),
                        error_code="unexpected")
        log_line(f"同步發生未預期錯誤：{type(exc).__name__}。"
                 "請查看 sync.log 並重新執行 --probe 診斷。")
        return result
    finally:
        state.close()


# ---------------------------------------------------------------------------
# 唯讀診斷（--probe）：輸出已去敏，可安全貼給助理看
# ---------------------------------------------------------------------------

def run_probe(config: dict, output_dir: Path, client: Any = None,
              lol_dir_override: Optional[str] = None) -> dict:
    report: dict[str, Any] = {
        "version": VERSION,
        "probe_time_iso": now_iso(),
        "lockfile_found": False,
        "client_online": False,
        "phase": None,
        "account_matches": None,
        "platform_id": None,
        "match_list_count": 0,
        "queue_distribution": {},
        "latest_mayhem_checks": None,
        "asset_counts": {"champions": 0, "items": 0, "augments": 0},
        "error_code": None,
        "next_step": None,
    }
    output_dir.mkdir(parents=True, exist_ok=True)

    if client is None:
        lockfile = find_lockfile(config, lol_dir_override)
        report["lockfile_found"] = lockfile is not None
        credentials = get_credentials(config, lol_dir_override)
        if credentials is None:
            report["error_code"] = "client_offline"
            report["next_step"] = ("請先開啟 League of Legends 客戶端並登入，"
                                   "再重新執行 --probe。")
            atomic_write_json(output_dir / "probe-report.json", report)
            return report
        client = LCUClient(credentials[0], credentials[1])
    else:
        report["lockfile_found"] = True

    try:
        try:
            phase = client.get_json("/lol-gameflow/v1/gameflow-phase")
            report["phase"] = phase if isinstance(phase, str) else str(
                phase.get("phase") if isinstance(phase, dict) else phase)
        except SyncError:
            report["phase"] = None

        summoner = client.get_json("/lol-summoner/v1/current-summoner")
        report["client_online"] = True
        if isinstance(summoner, dict):
            actual_id = summoner_riot_id(summoner)
            expected_id = str(config.get("expected_riot_id") or "")
            report["account_matches"] = bool(
                expected_id and actual_id
                and actual_id.lower() == expected_id.lower())
            platform = summoner.get("platformId")
            report["platform_id"] = platform if isinstance(platform, str) else None

        page = list_matches_page(client, 0, 20)
        report["match_list_count"] = len(page)
        distribution = Counter()
        latest_mayhem = None
        for game in page:
            distribution[str(game.get("queueId"))] += 1
            if latest_mayhem is None and is_mayhem(game):
                latest_mayhem = game
        report["queue_distribution"] = dict(distribution)

        maps = fetch_name_maps(client)
        report["asset_counts"] = maps.counts()

        if latest_mayhem is not None and isinstance(
                latest_mayhem.get("gameId"), int):
            detail = client.get_json(
                f"/lol-match-history/v1/games/{latest_mayhem['gameId']}")
            if isinstance(detail, dict):
                participants = detail.get("participants") or []
                augment_slots = []
                field_presence = {
                    "totalDamageDealtToChampions": False,
                    "totalDamageDealt": False,
                    "totalDamageTaken": False,
                    "totalHeal": False,
                    "totalDamageShieldedOnTeammates": False,
                    "item0": False,
                }
                for participant in participants:
                    if not isinstance(participant, dict):
                        continue
                    augments = extract_augments(participant, maps.augments)
                    augment_slots.append(len(augments))
                    stats = participant.get("stats") or {}
                    for field in field_presence:
                        if field in stats:
                            field_presence[field] = True
                report["latest_mayhem_checks"] = {
                    "participants": len(participants),
                    "augment_nonzero_slots_per_player": augment_slots,
                    "field_presence": field_presence,
                    "end_of_game_result": detail.get("endOfGameResult"),
                }
        if report["account_matches"] is False:
            report["next_step"] = ("目前登入帳號與設定不符，請確認登入帳號，"
                                   "或修改 config.json 的 expected_riot_id。")
        elif report["latest_mayhem_checks"] is None:
            report["next_step"] = ("最近對局中沒有海克斯大亂鬥，"
                                   "打一場後再執行 --probe 驗證欄位。")
        else:
            report["next_step"] = "診斷正常，可執行一次同步確認 Drive 資料夾出現對局 JSON。"
    except SyncError as exc:
        report["error_code"] = exc.code
        report["next_step"] = exc.message

    atomic_write_json(output_dir / "probe-report.json", report)
    return report


def print_probe_report(report: dict) -> None:
    print("=== ARAM LCU 唯讀診斷（已去敏，可安全分享）===")
    print(f"版本：{report['version']}　時間：{report['probe_time_iso']}")
    print(f"lockfile 找到：{'是' if report['lockfile_found'] else '否'}")
    print(f"客戶端在線：{'是' if report['client_online'] else '否'}"
          f"　phase：{report['phase']}")
    print(f"帳號相符：{report['account_matches']}　platformId：{report['platform_id']}")
    print(f"對局列表場數：{report['match_list_count']}　"
          f"queue 分布：{report['queue_distribution']}")
    print(f"名稱對照數量：{report['asset_counts']}")
    print(f"最近一場海克斯大亂鬥檢查：{report['latest_mayhem_checks']}")
    if report["error_code"]:
        print(f"錯誤代碼：{report['error_code']}")
    if report["next_step"]:
        print(f"下一步：{report['next_step']}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="ARAM 海克斯大亂鬥 LCU 唯讀同步（只讀賽後對局）")
    parser.add_argument("--config", default=str(SCRIPT_DIR / "config.json"),
                        help="設定檔路徑（預設同目錄 config.json）")
    parser.add_argument("--probe", action="store_true",
                        help="唯讀診斷，輸出去敏報告並寫 probe-report.json")
    parser.add_argument("--dry-run", action="store_true",
                        help="只掃描不寫入對局 JSON 與狀態")
    parser.add_argument("--reexport", action="store_true",
                        help="重新匯出已匯出過的對局")
    parser.add_argument("--output-dir", default=None,
                        help="覆寫輸出資料夾（Drive 同步資料夾內的專屬子資料夾）")
    parser.add_argument("--lol-dir", default=None,
                        help="覆寫 LoL 安裝目錄（lockfile 所在資料夾）")
    args = parser.parse_args(argv)

    try:
        config = load_config(Path(args.config))
    except SyncError as exc:
        print(f"錯誤：{exc.message}", file=sys.stderr)
        return 2
    output_dir = resolve_output_dir(config, args.output_dir)

    if args.probe:
        report = run_probe(config, output_dir, lol_dir_override=args.lol_dir)
        print_probe_report(report)
        print(f"診斷報告已寫入：{output_dir / 'probe-report.json'}")
        return 0 if report["error_code"] is None else 1

    result = sync_once(config, output_dir, lol_dir_override=args.lol_dir,
                       dry_run=args.dry_run, reexport=args.reexport)
    if result["status"] in ("ok", "client_offline", "in_game_skipped"):
        return 0
    return 1



def upload_to_worker(config, transformed):
    url = (config.get("worker_url") or "").strip()
    key = (config.get("worker_key") or "").strip()
    if not url or not key:
        return
    try:
        import urllib.request as _u
        req = _u.Request(url.rstrip("/") + "/aram/upload",
                         data=json.dumps(transformed, ensure_ascii=False).encode("utf-8"),
                         headers={"Content-Type": "application/json", "x-aram-key": key, "User-Agent": "ARAMWarCriminalSync/1.0"},
                         method="POST")
        _u.urlopen(req, timeout=15).read()
    except Exception as exc:
        log_line(f"Worker 上傳失敗（不影響 Drive 同步）：{exc}")


if __name__ == "__main__":
    raise SystemExit(main())
