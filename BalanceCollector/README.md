# BalanceCollector — 单腿跳跃落地实验原始数据采集工具

本项目为四人课程设计开发 Windows 电脑端实验原始数据采集工具。**当前已完成阶段 0
（资料/环境确认）、阶段 1（WT9011DCL-BT50 蓝牙 IMU 独立调试工具，已通过真实设备
10/50/100 Hz 采集验证）、阶段 2（被试信息、实验条件、组/试次流程核心引擎、事件与
试次记录、全局拍摄顺序清单、断点恢复与模拟流程）与阶段 3（中文 PySide6 桌面工作台，
含 IMU 扫描/连接/断开、大字提示、按钮状态限制、实时数值与原始曲线预览、提示音、模拟
模式与批处理启动文件）**。阶段 4 的完整真机联调（用工作台实际完成一组预实验并核对
拍摄顺序/空视频目录）待现场进行。

工作边界：只采集 IMU 原始数据与采集质量信息；不做姿态识别、视频分析、滤波、特征
提取、模型训练或最终运动评价；不读取/导入/复制/转码/等待视频文件；不控制手机摄像头。

---

## 1. 环境与安装

- 已验证环境：Windows 11，Python 3.13.5（`D:\Users\32213\miniconda3\python.exe`）。
- 依赖：`bleak==3.1.0`（BLE 库，会自动安装 `winrt-*` 依赖）。PySide6 已在本机安装
  6.8.3，阶段 1 不需要，留待阶段 3。
- 安装依赖（不会升级全局 Python）：

```powershell
cd e:\yzy\BalanceCollector
python -m pip install -r requirements.txt
```

硬件准备：WT9011DCL-BT50 按按键开机（指示灯闪表示广播等待连接，1 分钟未连接会
休眠停止闪灯但仍可被扫描，24 小时未连接自动关机）；电脑蓝牙已打开；IMU 靠近电脑。

---

## 2. 阶段 1 使用方法（命令行调试工具）

所有命令在 `e:\yzy\BalanceCollector` 目录下运行：

```powershell
# 1) 扫描附近 BLE 设备（列出名称、地址/标识、信号；WT 开头会标 [WT]，但不自动连接）
python imu_test.py scan --timeout 5

# 2) 连接设备并枚举 GATT 服务和 characteristic（查看 notify/write 候选 UUID）
python imu_test.py inspect --device <scan 得到的地址/标识>

# 3) 默认 10Hz 采集 25 秒（不向传感器发送任何配置指令）
python imu_test.py record --device <地址/标识> --duration 25

# 也可以不写 --device，先扫描再按序号选择设备
python imu_test.py record --duration 25
```

停止方式：

- 定时结束：`--duration 秒数`（默认 25；`--duration 0` 表示一直采集，直到按 Ctrl+C）。
- 手动停止：按一次 `Ctrl+C`，程序正常停止并保存已采数据，然后断开连接；结束后在
  交互式终端中会询问是否输入 `r` 重新连接并开始新一次采集（`--no-reconnect-prompt`
  可关闭询问）。
- 采集中 BLE 意外断开时：自动停止并保留已采数据，质量日志标记 `status: disconnected`，
  不会拼接或冒充连续数据。

常用参数：

| 参数 | 说明 |
|---|---|
| `--device <地址>` | 设备地址/标识；不填则扫描后交互选择。 |
| `--duration <秒>` | 采集时长，默认 25；0 表示按 Ctrl+C 停止。 |
| `--out <目录>` | 输出目录；默认 `data/imu_test/<UTC时间>`。已存在的路径会报错，不覆盖。 |
| `--set-rate 10\|50\|100` | 仅显式指定时，向 write characteristic 发送"解锁 → 设置回传速率 → 保存配置"指令，并把每条指令写入 `quality_log.json` 的 `commands`。默认不发送。 |
| `--notify-uuid <UUID>` | 存在多个 notify 候选时手动指定（用 `inspect` 输出中的 UUID）。 |
| `--write-uuid <UUID>` | 存在多个 write 候选且使用 `--set-rate` 时手动指定。 |
| `--display-interval <秒>` | 实时显示刷新间隔，默认 2 秒。 |
| `--timeout <秒>` | 连接超时，默认 20 秒。 |

注意：

- 资料没有给出 GATT UUID，程序不硬编码/不猜测 UUID，只根据实机枚举结果选择：
  只有一个 notify 候选时自动使用，多个候选时提示选择或要求 `--notify-uuid`。
- `--set-rate` 会**保存**到设备配置；之后不指定 `--set-rate` 时程序不会再修改设备，
  但设备可能仍保持上次速率。测试完 50/100 Hz 后如需恢复，可再用 `--set-rate 10`。
- 程序不会根据设备名称自动连接，避免连错设备。
- 实机提示（Windows 11 + bleak 3.1.0 已验证的注意点）：部分设备广播会被系统间歇性扫到，
  `scan` 一次没看到可以增加 `--timeout 10` 多扫几次；`record`/`inspect` 在连接前会在
  超时内自动重复扫描，拿到设备对象后再连接，无需手动配对。
- 本机实测 WT9011DCL-BT50 广播名为 `WT901BLE67`，枚举到 notify 为
  `0000ffe4-0000-1000-8000-00805f9a34fb`、write 为 `0000ffe9-0000-1000-8000-00805f9a34fb`
  （不同个体/固件请以现场 `inspect` 结果为准）。

---

## 3. 输出文件

每次采集生成一个独立目录（默认 `data/imu_test/<UTC时间戳>/`，真机独立测试数据，
不进入正式数据集）：

| 文件 | 内容 |
|---|---|
| `imu_raw.csv` | 解析后的运动数据：`sample_id, notification_id, receive_monotonic_ns, receive_utc, ax_g, ay_g, az_g, wx_deg_s, wy_deg_s, wz_deg_s, roll_deg, pitch_deg, yaw_deg, frame_index_in_notification` |
| `imu_notifications.csv` | 原始 BLE 通知：`notification_id, receive_monotonic_ns, receive_utc, byte_length, hex_data` |
| `quality_log.json` | 配置频率说明、设备/特征信息、起止时间、通知数、有效样本数、实测速率/间隔、长间隔、解析异常、断连记录、指令记录 |

字段定义、单位、时间基准与异常约定详见 [docs/Data_Dictionary.md](docs/Data_Dictionary.md)。
`receive_monotonic_ns` 为电脑统一单调时钟（`time.monotonic_ns()`），不是传感器采样时间；
协议默认帧无样本序号，无法计算精确传输丢包率。

---

## 4. 阶段 1 软件测试（模拟数据，无需硬件）

```powershell
cd e:\yzy\BalanceCollector
python -m unittest discover -s tests -v
```

当前结果：**50 项测试全部通过**：阶段 1 的 24 项（合成帧、有符号 int16、各轴换算、
多帧、跨通知拆包、载荷含 `55 61`、噪声重同步、寄存器回读帧、不完整帧、完整保存流程、
质量日志统计、长间隔、断连、指令记录、防覆盖等）+ 阶段 2 的 21 项（含无录像练习/
预实验模式 3 项，见第 6 节）+ 阶段 3 GUI 的 5 项离屏冒烟测试（见第 7 节，需
`QT_QPA_PLATFORM=offscreen`，测试内部已自动设置）。
测试全部使用合成数据和临时目录，不代表真机验证。

---

## 5. 真实 IMU 实机验收步骤（请在现场执行）

1. **默认 10 Hz（约 20–30 秒）**：
   ```powershell
   python imu_test.py record --device <地址> --duration 25
   ```
   将 IMU 静止放置/固定在腰部，观察实时显示：
   - 连接状态为已连接，通知数与有效样本数持续增加，解析异常尽量为 0；
   - 静止时加速度模长 `|a|` 大致接近 1 g（不要求极严格精度）；
   - 轻微转动传感器时角速度与角度有合理变化（不以单一精度阈值判定硬件故障）；
   - 实测样本率接近 10 Hz。
2. **50 Hz**（约 1–2 分钟，指令仅显式发送）：
   ```powershell
   python imu_test.py record --device <地址> --duration 65 --set-rate 50 --write-uuid <如有多个候选>
   ```
   检查 `quality_log.json` 中 `commands` 全部成功、`rate_configuration.configured_rate_hz`
   为 50，`measured.average_valid_sample_rate_hz`、`long_notification_gaps`、解析异常、
   断连记录。
3. **100 Hz**（约 1–2 分钟）：
   ```powershell
   python imu_test.py record --device <地址> --duration 65 --set-rate 100 --write-uuid <如有多个候选>
   ```
   同上检查；注意高频可能一个通知含多帧（`valid_samples_per_notification > 1`），
   以 `measured.average_valid_sample_rate_hz` 为准，不把设定值当实测值。
4. **文件检查**：打开 `imu_raw.csv`、`imu_notifications.csv`（Excel/文本编辑器均可），
   确认非空、字段清晰、行数与 `quality_log.json` 的 counts 一致；手动 Ctrl+C 停止一次，
   确认数据已保存、文件正常关闭。
5. 本机已实测（2026-12-17）：连接 `WT901BLE67`、GATT 枚举、默认 10 Hz 静止/动作、
   50 Hz、100 Hz 各约 1 分钟连续采集均成功，0 解析异常、0 长间隔；100 Hz 实测约
   99.4 Hz，建议正式采集采用 100 Hz。详见 `docs/Development_Log.md`。

**未在实机验证前，不代表已确认真实设备可以连接、收包、配置或稳定采集。**

---

## 6. 阶段 2：工作台核心引擎与模拟流程（无 GUI）

阶段 2 实现于 `src/balance_collector/`，阶段 3 的 PySide6 界面会直接复用：

- `models.py`：被试信息（编号/身高/左右腿长/惯用腿/鞋具/备注）校验、距离比例与目标
  距离计算（保留计算值与人工实设值）、试次结果多项代码、视频/IMU 设置规范化、默认
  正式计划（4 人×2 腿×3 距离×2 组×5 次=48 组/240 次）。
- `workspace.py`：工作区存储、唯一组 ID 与持久化全局拍摄顺序 `recording_index.csv`、
  `subject.json`、`metadata.json`、`events.csv`、`trials.csv`、`video_manifest.json`
  的增量/原子写入；创建组时先建 `imu/` 再建真正的空 `video/`。
- `workflow.py`：`Workbench` 与 `BlockWorkflow` 状态机（开始录像提示/确认、开始同步
  动作、准备/跳跃/可选落地粗略标记/保持至少 5 秒/放脚/填写结果/休息、结束同步动作、
  停止录像、IMU 结束；暂停/恢复；普通中止/紧急中止；程序重启断点续接并明确标记中断）。
- `simulation_runner.py`：虚拟时钟 + 合成 100 Hz IMU 帧驱动完整流程。
- 上述模块产生的全部文件字段与格式见 [docs/Data_Dictionary.md](docs/Data_Dictionary.md) 第 8–17 节。

运行模拟演示（**全部明确标记为模拟数据，只写入 `data/simulation/`，不会进入真实
`data/formal` 或 `data/pilot`**）：

```powershell
cd e:\yzy\BalanceCollector
python scripts/run_simulation.py
```

演示脚本会生成：1 个 5 次完整正式组（含多项结果、未知、未填、无落地标记、暂停恢复）、
1 个单次短片段组（人工实设距离）、1 个开始录像后紧急中止的预实验组；每个组目录包含
`metadata.json / events.csv / trials.csv / video_manifest.json / imu/{imu_raw.csv,
imu_notifications.csv, quality_log.json}` 和空的 `video/`，并输出正式实验计划/已完成/
剩余统计（48 组 240 次计划，模拟完成 2 组 6 次，剩余 46 组 234 次）。

阶段 2 测试覆盖（`python -m unittest discover -s tests -v` 中 18 项）：不同腿长与
距离计算、被试编号/数值输入校验、重复组号防覆盖、5 次流程、单次短片段流程、提前/
紧急中止、空视频目录自动创建、无视频文件仍继续下一组、全局拍摄顺序持久化、重启后
恢复进度与未完成组断点续接、结果多项/未知/未填保留、暂停时 IMU 继续记录、模拟数据
隔离标记、修改被试信息不影响历史组参数快照等。

> 阶段 2 尚未提供中文桌面界面（那是阶段 3 的内容）；当前可通过核心 API 或模拟脚本
> 使用，真实采集接入将在阶段 3 工作台中完成。

---

## 7. 阶段 3：中文桌面工作台（PySide6）

### 打开方式

**直接双击项目根目录下的 `启动工作台.bat`**（或 ASCII 名称的
`start_workbench.bat`，内容相同）即可打开（自动使用本机 conda Python，优先 pythonw
无黑框启动）；也可以在终端运行：

```powershell
cd e:\yzy\BalanceCollector
python workbench_gui.py
```

### 连接 / 断开 IMU（左侧“IMU 连接”）

1. 按按键打开 IMU（指示灯闪表示广播等待连接；若长时间未用请确认电量并重新开机）。
2. 点击 **“扫描设备”**（约 8 秒）→ 下拉框列出附近 BLE 设备，WT 开头设备带 `[WT]`
   标记并优先显示/预选，但**不会仅凭名称自动连接**。若列表中只有“(未知名称)”等
   非 WT 设备，说明 IMU 当时没有在广播（可能休眠/关机），这些设备不是 IMU，**不要
   往 notify UUID 填写它们的标准蓝牙 UUID**；请按按键唤醒 IMU（指示灯闪）后重新
   扫描。广播可能被 Windows 间歇性扫到，可多扫几次；选择非 WT 设备连接前会弹出
   确认提醒。本机 IMU 广播名是 `WT901BLE67`。
3. 选择设备；速率选项默认 **“连接时不修改设备配置”**（以实测速率为准），必要时可选
   10/50/100 Hz（会发送解锁→设置速率→保存配置指令并记录）。一般无需填写高级选项
   （notify/write UUID 仅在多候选时需要，用 `python imu_test.py inspect` 查看）。
4. 点击 **“连接 IMU”**：顶部连接状态变为绿色 **“IMU 已连接：WT901BLE67”**，按钮变为
   **“断开 IMU”**，下方显示设备地址、notify UUID 和速率配置；此时实时数值/曲线开始
   显示原始数据。若连接失败会弹出中文原因提示（确认设备开机、在附近、电脑蓝牙开启）。
5. 点击 **“断开 IMU”** 断开连接。若本组正在采集/流程进行中，会先确认并中止本组
   （保留已采集数据与未完成状态）再断开。

**断连处理**：真实采集中 BLE 意外断开时，工作台自动暂停流程、在 `events.csv` 写入
`ble_disconnect`、在 `quality_log.json` 记录断连与长间隔、在 `metadata.json` 记录
技术异常并更新 `recording_index.csv` 备注；重新连接后写入 `ble_reconnect` 并保持暂停，
由记录者确认后恢复，数据空缺如实保留，不冒充连续采集。

### 操作流程（界面）

- **左侧**：填写被试信息（编号 S01–S04 可编辑、身高、左右腿长、惯用腿、鞋具、备注）
  可先点“保存/更新被试信息”；选择采集类型（预实验/熟悉练习/正式实验）、起跳落地腿、
  距离比例（50/75/100%，界面实时显示计算目标距离，可人工填写实际布置距离）、每组
  次数（默认 5，可改 1 次短片段）、**是否录制视频**、视频设置（可选标称参数）、
  IMU 佩戴备注，然后点击**“创建新组”**（唯一组 ID + 持久化全局拍摄顺序号，先建
  `imu/` 再建空 `video/`）。
  - **“本组录制视频”复选框**：熟悉练习/预实验可取消勾选——流程直接跳过录像/同步
    提示、只采 IMU 练习数据，试次完成即保存结束；metadata/manifest 记
    `video_enabled=false`，索引 note 标“未录像（熟悉练习/预实验）”，视频确认标记
    保持 false，`video/` 为空。正式实验强制勾选录像、不可取消。
- **顶部**：模式标识、IMU 连接状态、实时有效样本数（通知/解析异常）、实测速率、
  本组采集时长、文件保存状态；右侧大字字号（24–72pt）与全屏（F11/Esc）。
- **中央**：大字号当前指令（默认 42pt，可调/全屏），下方黄色提示条显示落地保持/
  休息倒计时、暂停/断连提示等；下方为本次情况多选框（正常完成/补偿落脚/偏离目标/
  未完成/技术异常/其他/未知，可多选；不勾选=未填；未知与未填分开保留）和本次备注；
  再下方为按状态启用的操作按钮：
  - 视频与同步：开始采集本组（提示开始录像）→ 视频已开始 → 开始同步动作已完成 →
    结束同步动作已完成 → 视频已停止（结束本组并保存 IMU）。
  - 试次流程：已准备好（提示跳跃）→ 确认落地（粗略标记，可选）→ 可以放脚，休息
    （有落地标记时需满默认 5 秒才可点击；未标记时可直接放行但会记录“不能确认落地后
    满5秒”；另有“强制放行（异常/安全）”）→ 结束本次并保存情况 → 下一次动作。
  - 流程控制：暂停流程/恢复流程（暂停期间 IMU/视频继续记录，不丢数据）、中止本组、
    紧急中止（安全优先，不要求完成剩余同步动作，保留已有数据/原因/未完成状态）。
  - 状态不允许的按钮自动禁用，重复点击被拒绝。
- **右侧**：最近九轴原始数值与 |a|、简单实时曲线（可选通道，原始数据预览，不做信号
  分析，约 5Hz 刷新不影响 100Hz 原始保存）、提示音开关与音量（开始/结束录像提示音
  可由视频麦克风录到，但仅辅助、不是硬件精确同步）、当前组编号/拍摄顺序号/IMU 保存
  目录/空视频目录、打开本组目录按钮、本组实验备注（保存到 metadata 的
  `experiment_notes`）。
- **模拟模式**：左上角可切换“模拟模式（演示，SIMULATED）”，界面黄色醒目标识，内部
  合成 100Hz 模拟数据，全部写入 `data/simulation/`（metadata/quality_log 标记
  simulated），不会写入 `data/formal`、`data/pilot` 或真实 `data/recording_index.csv`。
- 真实采集数据写入 `data/pilot/`（练习/预实验）或 `data/formal/`（正式实验），全局
  拍摄顺序清单为 `data/recording_index.csv`，字段详见 `docs/Data_Dictionary.md`。

GUI 离线测试（5 项，离屏模式）：`tests/test_gui.py` 覆盖模拟模式完整单次流程、暂停/
恢复/紧急中止、真实模式连接状态显示与真实数据目录路径写入、设备选择（不默认选中
未知设备/WT 优先）、不录像练习模式；不访问真实蓝牙。

---

## 8. 项目结构

```text
BalanceCollector/
  README.md
  requirements.txt
  .gitignore
  imu_test.py
  workbench_gui.py             # 阶段 3 桌面工作台入口
  启动工作台.bat               # 双击打开工作台（中文名）
  start_workbench.bat          # 双击打开工作台（内容相同的 ASCII 名备用）
  scripts/
    run_simulation.py          # 阶段 2 模拟流程演示（SIMULATED）
  docs/
    Experiment_Plan.md
    Data_Dictionary.md
    Development_Log.md
  src/balance_collector/
    __init__.py
    protocol.py
    commands.py
    storage.py
    session.py
    imu_client.py
    simulator.py
    cli.py
    clock.py                   # 系统时钟/虚拟时钟
    models.py                  # 被试/条件/结果/计划模型与校验
    workspace.py               # 组存储、全局索引、原子写入
    workflow.py                # Workbench/BlockWorkflow 状态机与恢复
    simulation_runner.py       # 阶段 2 模拟流程驱动
    ble_worker.py              # 阶段 3 BLE 后台线程（信号桥）
    gui.py                     # 阶段 3 PySide6 工作台界面
  tests/
    test_protocol.py
    test_session_storage.py
    test_workflow.py
    test_gui.py
  data/
    imu_test/                  # 阶段 1 真机独立测试
    simulation/                # 阶段 2/3 模拟数据（独立工作区与索引）
    pilot/ formal/             # 真实采集数据（工作台创建真实组时生成）
    recording_index.csv        # 真实采集全局拍摄顺序（开始真实采集时创建）
```

开发过程、已知协议要点、待实机确认项与测试记录见
[docs/Development_Log.md](docs/Development_Log.md)。
