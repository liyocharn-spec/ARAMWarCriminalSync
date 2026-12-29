# ARAM 海克斯大亂鬥戰犯同步程式（ARAMWarCriminalSync）

把你自己已結束的海克斯大亂鬥對局，自動同步成 JSON 到 Google Drive，
供 Muse 助理每天 00:30 分析「誰是戰犯」。初次設定完成後，日常不需要任何手動操作。

## 它如何運作

1. Windows 工作排程器每 10 分鐘（以及登入時、每日 00:25）執行 `aram_sync.py`。
2. 程式唯讀本機 League of Legends 客戶端（LCU）的賽後對局紀錄，
   篩出海克斯大亂鬥（queueId 2400），一場寫一個 JSON 到 Drive 同步資料夾的
   `ARAMWarCriminalSync\matches\match-<gameId>.json`，並更新 `heartbeat.json`。
3. Google Drive for desktop 自動把檔案上傳到雲端。
4. Muse 助理每天 00:30 讀取 Drive 中的新對局，分析前一天 00:30 到當天 00:30
   的場次並回報。電腦關機前來不及同步的最後一場，下次開機會自動補送，
   隔天以「遲到補登」標示，不會遺失也不會重複。

對戰進行中程式會直接跳過該輪，不讀取任何對戰資訊。客戶端未開啟時也直接結束，
下次開啟後自動補抓（往回最多 14 天 / 300 場）。

## 初次設定（約 15～30 分鐘，一次性）

1. **安裝 Python 3.10 以上**（已有可跳過）
   - 到 https://www.python.org/downloads/ 下載安裝
   - 安裝時務必勾選 **「Add python.exe to PATH」**
2. **安裝 Google Drive for desktop**（已有可跳過）
   - https://www.google.com/drive/download/ ，安裝後登入你的 Google 帳號，
     確認同步正常（工作列 Drive 圖示顯示已同步）
3. **在 Muse 連接 Google Drive**
   - 回到 Muse 聊天，點助理提供的「連接 Google Drive」並授權
     （要與第 2 步同一個 Google 帳號）
4. **解壓縮本程式包**到固定位置，例如 `C:\ARAMWarCriminalSync\`
   （不要放在會被清掉的暫存資料夾；之後不要移動，移動後需重跑安裝）
5. **執行安裝程式**（一般權限即可，不需系統管理員）：
   在程式資料夾按右鍵「在終端機中開啟」，執行：
   ```
   powershell -ExecutionPolicy Bypass -File .\install.ps1
   ```
   安裝程式會自動偵測 Python、Drive 資料夾與 LoL 目錄，寫入 `config.json`，
   註冊排程，並立即跑一次唯讀診斷（`--probe`）與同步測試。
6. **開啟 LoL 客戶端並登入** Tehsiu#5487，確認 Drive 的
   `ARAMWarCriminalSync` 資料夾出現 `heartbeat.json` 與 `matches\` 內的對局 JSON。
7. 回 Muse 聊天告訴助理「同步成功」，助理會設定每日 00:30 分析排程。

## 檔案說明

| 檔案 | 說明 |
|---|---|
| `aram_sync.py` | 同步程式本體（Python 標準函式庫、純文字可審查） |
| `install.ps1` / `uninstall.ps1` | 安裝 / 移除程式 |
| `config.json` | 安裝時產生的設定（預期帳號、輸出與 LoL 路徑） |
| `config.example.json` | 設定範例 |
| `state.db` | 本機去重狀態（已匯出的 gameId） |
| `sync.log` | 本機執行紀錄（不含憑證） |
| `VERSION` | 程式版本 |

Drive 輸出資料夾內：`matches\match-<gameId>.json`（一場一檔）、
`heartbeat.json`（最後執行狀態）、`probe-report.json`（診斷報告）。

常用指令（在程式資料夾執行）：

```
python aram_sync.py --probe      # 唯讀診斷（報告已去敏，可貼給助理）
python aram_sync.py --dry-run    # 只掃描不寫入
python aram_sync.py --reexport   # 重新匯出已匯出過的對局
```

## 安全與隱私

- **唯讀**：只對本機客戶端發出 GET 請求，端點有白名單；
  不讀遊戲記憶體、不注入、不自動操作（不自動接受/選角/送訊息）。
- **憑證不離開本機**：LCU 連線密碼只存在記憶體，絕不寫入 log、JSON 或設定檔；
  程式本身不保管任何雲端帳號憑證，同步由 Drive for desktop 用它自己的登入完成。
- **JSON 最小化**：只保留分析需要的欄位（英雄、KDA、傷害、承傷、治療、裝備、
  海克斯、時間、勝敗）；puuid、summonerId、accountId、聊天憑證等一律不輸出。
  但戰犯報告需要點名，JSON 會包含 10 位玩家的 Riot ID 與英雄，
  請不要把 `ARAMWarCriminalSync` 資料夾分享給其他人。
- **不計算海克斯勝率**，資料只供你私人分析，不公開發布。

## 故障排除

- **heartbeat 一直是 client_offline**：LoL 客戶端未開啟或未登入。
  開啟並登入後，排程 10 分鐘內會自動補抓；也可手動執行 `python aram_sync.py --probe`。
- **account_mismatch**：目前登入的不是 Tehsiu#5487。
  換回正確帳號，或修改 `config.json` 的 `expected_riot_id`。
- **Drive 沒有新檔案**：確認 Drive for desktop 已登入、同步未暫停、
  電腦有網路；檢查 `sync.log` 最後幾行與 `heartbeat.json` 的 status。
- **install.ps1 被執行原則擋下**：用上面附 `-ExecutionPolicy Bypass` 的指令執行；
  這只影響該次執行，不會改系統設定。
- **防毒軟體警告**：本程式是純文字 Python 腳本、無打包 exe；
  若防毒攔截排程執行，請把程式資料夾加入允許清單後重跑 `install.ps1`。
- **客戶端改版後抓不到**：LCU 是未正式支援介面，端點可能變動。
  先執行 `--probe`，把 `probe-report.json` 貼給助理，助理會更新程式；
  更新時用新版檔案覆蓋後重跑 `install.ps1` 即可（設定與去重狀態保留）。
- **想確認排程存在**：開啟「工作排程器」，找 `ARAMWarCriminalSync`。

## 更新與移除

- **更新**：下載新版程式包，覆蓋 `aram_sync.py` 等檔案後重跑 `install.ps1`。
- **移除**：執行 `powershell -ExecutionPolicy Bypass -File .\uninstall.ps1`，
  預設只移除排程、保留資料與設定；刪除與否會逐項詢問。
  Muse 端的每日分析排程需另外在聊天中請助理停止。

## 風險聲明

LCU 是 Riot 未正式支援的本機介面。Riot 官方表示使用 LCU 的應用在 Vanguard 下
「仍預期可運作」，本程式也只讀取自己已結束對局的結算資料、不提供任何即時優勢；
但官方沒有提供安全名單或保證，未來政策或客戶端改版可能使本程式失效。
使用本程式即表示你理解並接受此風險；若不放心，可隨時執行 `uninstall.ps1` 移除。
本程式與 Riot Games 無關，未獲其背書。
