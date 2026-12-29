# 海克斯大亂鬥戰犯榜同步程式

裝在你電腦上，自動把你打完的海克斯大亂鬥對局上傳到廢文區Bot，
每天 20:00 總結附戰犯榜。只讀賽後紀錄，對戰中不讀。

## 安裝（約 5 分鐘）

1. 裝 Python 3.10+：https://www.python.org/downloads/ （勾 Add to PATH）
2. 下載本 repo：Code → Download ZIP，解壓到固定資料夾（例如 `D:\ARAMWarCriminalSync\`，之後不要移動）
3. 在資料夾右鍵「在終端機中開啟」，執行：
   ```
   powershell -ExecutionPolicy Bypass -File .\install.ps1
   ```
4. 打開產生的 `config.json`，改三個地方：
   - `expected_riot_id` 改成你的 Riot ID（例：`野格炸斷#tw2`）
   - `worker_url` 填 `https://line-group-gemini-bot.liyocharn.workers.dev`
   - `worker_key` 填佑荃私訊給你的金鑰
5. 開 LoL 登入，執行 `python .\aram_sync.py --reexport` 測試，沒跳錯誤就是成功。

之後每 10 分鐘自動同步，不用再管。

## 說明
- 只上傳你參加的海克斯對局（queueId 2400）賽後數據：KDA、傷害、承傷、裝備、海克斯。
- 不讀聊天、不碰密碼、對戰中跳過。
- 移除：`powershell -ExecutionPolicy Bypass -File .\uninstall.ps1`
