# 开发日志（Development Log）

本项目遵循分阶段开发要求：**当前只完成阶段 0 与阶段 1，阶段 1 等待用户用真实
WT9011DCL-BT50 实机验证通过后，才进入阶段 2–3（工作台）开发。**

---

## 阶段 0：资料阅读、环境检查与协议确认项（2026-12-17）

### 已阅读资料

| 资料 | 位置 | 用途 |
|---|---|---|
| 《蓝牙5.0协议.docx》 | 工作区根目录（用户提供） | 默认数据帧、寄存器回读帧、换算公式、配置指令 |
| 《IMU产品介绍.docx》 | 工作区根目录（用户提供） | WT9011DCL-BT50 规格、BLE5.0、输出频率范围与默认值 |
| 《Balance_Experiment_Plan_v2.md》 | 已复制到 `docs/Experiment_Plan.md` | 实验流程、编号与数据保存要求 |
| 《动态平衡评估系统-项目策划书.docx》 | 工作区根目录（背景参考） | 项目分工与本成员工作范围边界 |
| 《Balance_Collector_Codex_Prompt_v2.md》 | 工作区根目录（任务指令） | 分阶段要求与验收标准 |

### 环境检查结果（本机实测）

- 操作系统：Windows 11 Home China 10.0.26100。
- Python：3.13.5（`D:\Users\32213\miniconda3\python.exe`，conda 环境），未升级或更改全局 Python。
- PySide6：6.8.3 已存在（阶段 1 不使用，留待阶段 3 桌面工作台）。
- bleak：初始未安装；执行 `python -m pip install bleak` 安装 **bleak 3.1.0**，并由 pip
  自动安装配套 `winrt-*` 依赖（winrt-runtime 4.2.1 等）。未升级其他已有包。
- BLE 适配器可用性：运行 `python imu_test.py scan --timeout 3` 成功扫描到周边多个 BLE
  广播设备（无 WT 前缀设备；这是正常的，现场测试时 IMU 需开机并在附近）。说明本机
  Bleak/WinRT 扫描链路可用；**尚未连接任何真实 IMU**。

### 已从资料确认的协议

1. **通信方式**：BLE 5.0（非传统蓝牙串口，不需要 COM 口）。
2. **默认输出**：约 10 Hz（规格书：输出速率 0.2–200 Hz，默认 10 Hz；50–200 Hz 数据打包传输）。
3. **默认运动数据帧**：20 字节，`0x55 0x61` 开头，后接 9 个小端有符号 int16，顺序为
   `Ax, Ay, Az, Wx, Wy, Wz, Roll, Pitch, Yaw`（低字节在前、高字节在后）。
   - 加速度：`raw / 32768 * 16`（g）
   - 角速度：`raw / 32768 * 2000`（deg/s）
   - 角度：`raw / 32768 * 180`（deg）
4. **资料中的明显错误**：第 3–4 页角速度公式中 WY、WZ 疑似复制了 WX 的字节；默认帧
   说明中混入“位移”字样。实现时按字段表与输出模式定义处理：各轴使用各自低/高字节；
   默认按加速度+角速度+角度解析（`0x96=0` 的默认模式），不机械复制错误公式。
5. **寄存器回读帧**：发送 `FF AA 27 XX 00` 后设备回传 `0x55 0x71` 开头的 20 字节帧，
   不是默认运动样本，不作为运动样本解析，只单独计数。
6. **配置指令**：解锁 `FF AA 69 88 B5`（10 秒内有效）；设置回传 `FF AA 03 RATE 00`
   （`06`=10Hz，`08`=50Hz，`09`=100Hz）；保存配置 `FF AA 00 00 00`。
   默认帧没有文档定义的校验和或样本序号。

### 待真实设备确认的内容（不猜测、不编造）

1. 实际设备广播名称（预期 WT 开头）与地址/标识。
2. 实际 GATT 服务与 characteristic UUID 及属性（资料未给出，必须 `inspect` 实机枚举）。
   notify 用于订阅数据；write 用于发送配置指令。若存在多个候选，需要通过
   `--notify-uuid` / `--write-uuid` 明确指定。
3. 默认 10 Hz 下每个 BLE 通知是否正好 20 字节/1 帧；50/100 Hz 时通知如何打包
   （单通知多帧、或帧跨通知拆包）。
4. `0x61` 默认帧实际字段是否符合加速度+角速度+角度（即设备 `0x96` 是否为 0）。
5. 发送解锁/设置速率/保存指令是否实际生效，写入应使用 write-without-response 还是
   write-with-response，是否有配对/鉴权要求。
6. 实测 10/50/100 Hz 的接收速率、长间隔、解析异常与断连情况，据此确定正式采集频率
   （优先 100 Hz，不稳定用 50 Hz，仍不可靠则暂停排查）。
7. 硬件端佩戴方向与三轴符号约定（用于后续分析，不影响原始保存）。

---

## 阶段 1：IMU 独立调试工具（2026-12-17）

### 已实现内容

创建项目目录 `BalanceCollector/`（英文命名，界面/说明为中文）：

```text
BalanceCollector/
  README.md
  requirements.txt
  .gitignore
  imu_test.py                      # 命令行入口：scan / inspect / record
  docs/
    Experiment_Plan.md             # 实验方案副本
    Data_Dictionary.md             # 字段、单位、时间基准、异常约定
    Development_Log.md             # 本文件
  src/balance_collector/
    __init__.py                    # 版本 0.1.0，schema 1.0
    protocol.py                    # 0x55 0x61 帧解析、流式拆包/重同步、异常记录
    commands.py                    # 解锁/设置回传速率/保存指令构造
    storage.py                     # imu_raw.csv / imu_notifications.csv / quality_log.json 写入
    session.py                     # 采集会话：时间戳、统计、长间隔、断连、收尾
    imu_client.py                  # Bleak 封装：扫描、GATT 枚举、notify/write、断开
    simulator.py                   # 仅测试用的帧编码工具（合成数据）
    cli.py                         # 命令行流程、实时显示、Ctrl+C 正常停止
  tests/
    test_protocol.py               # 协议解析独立模拟测试（18 项）
    test_session_storage.py        # 会话/保存/质量日志/防覆盖测试（6 项）
  data/
    imu_test/                      # 真实设备独立测试输出（当前为空）
    simulation/                    # 预留给阶段 2 模拟数据（当前为空）
```

功能要点：

- `scan`：BLE 扫描列出名称、地址/标识、信号；WT 开头设备优先标注但不自动连接。
- `inspect`：连接设备并枚举所有 GATT 服务与 characteristic（UUID、属性、描述），
  标记 notify/write 候选。
- `record`：
  - 支持 `--device` 或扫描后交互选择；连接后可手动 Ctrl+C 停止（正常保存）或按
    `--duration` 定时结束；结束后交互式询问是否重新连接再次采集。
  - 实时显示连接状态、通知数、有效样本数、解析异常数、寄存器帧数、实测样本率、
    最新九轴数值与加速度模长。
  - 流式解析器处理：单通知多帧、帧跨通知拆包、载荷中出现 `55 61` 不被误拆、
    噪声重同步、`0x55 0x71` 回读帧单独计数、不完整帧在结束时记为异常。
  - 保存 `imu_raw.csv`（14 列，含 `frame_index_in_notification`）、
    `imu_notifications.csv`（通知编号、接收时间、字节数、HEX）、`quality_log.json`
    （配置、起止、计数、实测速率/间隔/长间隔、解析异常、断连、指令、说明）。
  - 文件增量写入；每秒后台 flush 并更新质量日志快照（不阻塞 BLE 通知回调）；
    正常停止/断连/错误时关闭文件并保留已采数据。
  - 默认**不发送任何配置指令**；只有显式 `--set-rate 10|50|100` 才在确认 write
    characteristic 后按"解锁 → 设置速率 → 保存"发送并记录，失败即中止。
  - 输出目录唯一、不覆盖；真实测试数据只写入 `data/imu_test/`。

### 实际执行的命令与结果

在工作目录 `e:\yzy`：

1. 读取三份 `.docx` 与两份 `.md` 资料（用 Python 标准库 `zipfile` + `xml.etree`
   提取文本，未安装额外解析库）。
2. `python --version` → `Python 3.13.5`；`python -c "import PySide6; print(...)"` →
   6.8.3；`import bleak` → 未安装。
3. `python -m pip install "bleak"` → 成功安装 `bleak-3.1.0` 及 winrt 依赖。
4. 用 `inspect.signature` 核对 bleak 3.1.0 API（`BleakScanner.discover(return_adv=True)`、
   `BleakClient`、`start_notify`、`write_gatt_char`）。
5. 首次测试：
   `cd BalanceCollector && python -X utf8 -m unittest discover -s tests -v`
   → 运行 24 项，2 项失败：
   - `test_encode_physical_roundtrip`：陀螺仪 10.0 deg/s 编码后量化误差 0.00977，超出
     `places=2` 容差（1 LSB ≈ 0.061 deg/s）。
   - `test_full_save_csv_and_quality_log`：`ay_g=-0.02` 量化后为 `-0.02002`，超出
     `places=5` 容差（1 LSB = 0.0005 g）。
   判定为**测试容差设置过严**，不是解析/保存错误；把这两处断言改为符合实际量化的容差。
6. 修复后重新运行测试：`Ran 24 tests ... OK`（全部通过）。
7. `python -X utf8 imu_test.py --help` → 正常显示中文帮助与三个子命令。
8. `python -X utf8 imu_test.py scan --timeout 3` → 本机 BLE 扫描正常返回周边设备列表
   （未发现 WT 设备，未进行任何设备连接或指令发送）。

### 测试覆盖（均为合成数据/临时目录，不依赖硬件）

- 有符号 int16 解码、九个轴顺序/缩放/负数/各自字节；WY、WZ 独立字节验证。
- 单帧通知；单通知 3 帧（帧索引 0,1,2）；帧跨 2 次通知拆包；逐字节拆包。
- 载荷内含 `55 61` 的帧不被误判为新帧（连续两帧验证）。
- 前导噪声 + 未知标志位重同步，异常记录数量与类型正确。
- `0x55 0x71` 寄存器回读帧不进入运动样本。
- 不完整帧/残留单字节/空通知的异常记录，不生成假样本。
- 指令字节与速率映射（10/50/100 Hz）。
- 完整写入流程：CSV 表头与列、行数与统计一致、HEX 原始通知、质量日志中间快照与
  最终快照、实测速率约 10 Hz、最大间隔 0.1 s（会话/存储/防覆盖测试共 6 项）。
- 异常同时保存、多帧 frame_index、寄存器帧计数、长间隔 2.9 s 记录、断连、指令记录、
  结束后的写入保护、已存在目录拒绝覆盖、默认输出目录自动追加后缀。

### 实机联调记录（2026-12-17，进行中）

用户开机后现场连接 WT9011DCL-BT50，实际结果：

- 广播名称：`WT901BLE67`；BLE 地址/标识：`DA:78:24:DA:D8:C9`（该地址仅针对此台设备，
  程序未硬编码；现场以 `scan` 结果为准）。
- 实测 GATT 枚举（`inspect` 成功）：
  - 服务：`0000ffe5-0000-1000-8000-00805f9a34fb`
  - notify：`0000ffe4-0000-1000-8000-00805f9a34fb`（properties: notify）
  - write：`0000ffe9-0000-1000-8000-00805f9a34fb`（write-without-response, write）
  - 通用 GAP 服务的 `00002a00`（Device Name）也带 write 属性，属于无关候选；
    程序在选择 write 特征时优先限定在与 notify 相同的服务内，避免误选。
- 遇到并修复的问题：
  1. bleak 3.1.0 在 Windows 上给 `BleakClient` 传地址字符串（内部
     `find_device_by_address`）时报 `Device with address ... was not found`；
     改为先扫描获得 `BLEDevice` 对象再传给 `BleakClient`，实测连接成功。
  2. 该设备广播被 Windows 扫到呈间歇性（同一地址多次 5 s 扫描有时出现、有时不出现）；
     `imu_client._resolve_device` 改为在总超时（默认 15 s）内分段重复扫描直到按地址
     匹配到设备对象（仍不按名称自动连接）。
- 真机默认速率（未发送任何配置指令）采集：
  `python imu_test.py record --device DA:78:24:DA:D8:C9 --duration 25 --no-reconnect-prompt`
  - 输出目录：`data/imu_test/20261217T075555Z/`
  - 状态 `completed`；通知 249、有效样本 249、解析异常 0、寄存器回读帧 0、断连 0；
  - 实测有效样本速率 9.925 Hz，平均样本间隔 100.753 ms，最大间隔 0.140567 s，
    超过 1 s 长间隔 0 次；
  - 静止时加速度模长最小/平均/最大 = 0.990 / 1.003 / 1.020 g，符合接近 1 g 的预期；
  - CSV 行数与质量日志计数一致（各 249 行），通知均为 20 字节 `55 61 ...`。
- 真机动作验证（用户手持 IMU 绕各轴转动 30 s，默认速率、未发送配置指令）：
  输出目录 `data/imu_test/20261217T075724Z/`，通知 299、有效样本 299、解析异常 0、
  断连 0，实测速率 9.924 Hz，最大接收间隔 0.185 s；各轴角速度范围约
  WX -553.8~+254.3、WY -572.5~+532.0、WZ -435.9~+418.8 deg/s，角度范围
  Roll 168.8°、Pitch 152.2°、Yaw 247.1°，加速度模长 0.696~1.397 g（含转动加速），
  角速度与角度随动作合理变化。数据保存与统计一致。
- **50 Hz 实测**（`--set-rate 50 --duration 65`，输出 `data/imu_test/20261217T075848Z/`）：
  - 解锁 `FF AA 69 88 B5`、设置速率 `FF AA 03 08 00`、保存 `FF AA 00 00 00`
    三条指令写入均成功，记录于 `commands`（`before_recording_start: true`）；
  - 通知 1612、有效样本 3224（每通知 2 帧，`frame_index_in_notification` 0/1 各 1612），
    解析异常 0、断连 0、超过 1 s 长间隔 0；
  - 实测速率 49.699 Hz，平均间隔 20.121 ms，最大间隔 0.0868 s；
  - 文件行数与质量日志计数一致。
- **100 Hz 实测**（`--set-rate 100 --duration 65`，输出 `data/imu_test/20261217T080009Z/`）：
  - 解锁、设置速率 `FF AA 03 09 00`、保存三条指令均成功；
  - 通知 1613、有效样本 6452（每通知 4 帧，帧索引 0–3 各 1613），解析异常 0、
    断连 0、超过 1 s 长间隔 0；
  - 实测速率 99.406 Hz，平均间隔 10.060 ms，最大间隔 0.0867 s；
  - 文件行数与质量日志计数一致。
- 频率选择结论：**优先采用 100 Hz**（实测稳定、无异常、无明显长间隔），50 Hz 作为
  备用。注意设备已通过保存指令将回传速率配置为 100 Hz；如需恢复默认 10 Hz，可发送
  `--set-rate 10`。
- 实机联调后重新运行单元测试：24 项全部通过。

### 尚未完成 / 未验证

- Ctrl+C 手动停止、采集中意外断连、重连提示等真机路径尚未逐一实测（代码已实现，
  时间到自动结束与保存已实测）。
- 阶段 2（被试信息、实验条件、模拟流程、录制索引）、阶段 3（PySide6 工作台）、
  阶段 4（联调）**尚未开始**，按任务要求等待用户确认阶段 1 后执行。
- 未实现视频导入/读取/控制/占位文件等任何功能（符合边界要求）。

### 当前状态

阶段 1 软件实现与模拟测试完成（24/24 通过）；真机连接、GATT 枚举、默认 10 Hz
静止/动作采集、50 Hz 与 100 Hz 配置及约 1 分钟连续采集、文件保存均实测通过，
实测 100 Hz 稳定，建议正式采集采用 100 Hz。等待用户最终确认真实 IMU 测试通过
（含可选手动 Ctrl+C 停止验证）后再进入阶段 2。

---

## 用户复现步骤（阶段 1）

```powershell
cd e:\yzy\BalanceCollector
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
python imu_test.py --help
python imu_test.py scan --timeout 5
python imu_test.py inspect --device <scan 得到的地址/标识>
python imu_test.py record --device <地址/标识> --duration 25
```

更多实机验收步骤与 `--set-rate` 用法见 `README.md`。

## 下一步计划（用户确认阶段 1 通过后）

- 阶段 3：PySide6 中文桌面工作台集成（调用阶段 2 核心引擎 + 阶段 1 BLE 采集）。

---

# 阶段 2：被试信息、实验条件、事件时间戳与本地存储（2026-12-17）

## 已实现内容

新增/修改模块（`src/balance_collector/`）：

- `clock.py`：`SystemClock`（`time.monotonic_ns()` + UTC）与 `VirtualClock`（模拟用可控时钟）。
- `models.py`：被试信息校验（编号格式/身高/左右腿长/惯用腿/鞋具/备注）、
  `BlockRequest` 与条件计算（腿长×比例=计算距离，保留人工实设值与 `target_distance_source`）、
  视频设置（人工标称参数/未填写来源区分）、IMU 设置、试次结果多项代码
  （`normal_complete, compensatory_step, off_target, not_completed, technical_issue,
  other, unknown`；未知与留空分开）、默认正式计划 `PlanConfig`（4 人×2 腿×3 距离×2 组×5 次
  = 48 组 / 240 次；每人 12 组 / 60 次；每组默认 5 次，可改为 1 次或其他短组）。
- `workspace.py`：
  - `Workspace(root_dir, data_source)`：真实工作区 `data/`、模拟工作区 `data/simulation/`
    完全分离，各自维护 `recording_index.csv`（全局拍摄顺序、跨被试/跨组、持久化不复用）。
  - 组目录 `root/(pilot|formal)/<subject_id>/<block_id>/`，组 ID `Sxx_Bnn` 跨
    pilot/formal 与磁盘目录检查、跳过已占用不覆盖。
  - `BlockStorage`：`events.csv`、`trials.csv` 追加即 flush；`metadata.json`、
    `video_manifest.json`、`recording_index.csv` 采用写临时文件再原子替换。
  - `subject.json` 保存最新基本情况；组 `metadata.json` 保存创建时被试快照。
- `workflow.py`：
  - `BlockWorkflow` 状态机：`CREATED → AWAITING_VIDEO_START_CONFIRM →
    AWAITING_SYNC_START_CONFIRM → TRIAL_READY → TRIAL_JUMPING →
    TRIAL_RELEASE_PROMPTED → TRIAL_REST → … → AWAITING_SYNC_END_CONFIRM →
    AWAITING_VIDEO_STOP_CONFIRM → COMPLETED`，另有 `ABORTED` / `EMERGENCY_ABORTED`。
  - 严格状态限制（重复点击/错序抛 `WorkflowError` 且不写事件）；默认落地标记后至少
    5 秒才允许“可以放脚，休息”，未标记/强制提前放行写入备注；休息默认约 10 秒可延长；
    暂停只停流程推进，IMU 通知继续写入；紧急中止与普通中止分开保留数据、原因与未完成
    试次（`trial_state=interrupted`）。
  - 创建组时先建 `imu/` 再建真正的空 `video/`；全程不在 `video/` 写入任何文件。
  - 事件 `event_class` 区分 `cue`（电脑提示）/ `operator`（人工确认填写）/
    `operator_mark`（粗略落地按键）/ `system` / `flow`；manifest 关联开始/结束视频与
    同步动作的 cue/confirmed 事件；不含虚构视频文件名或导入状态。
  - `Workbench.update_subject` 只更新 subject.json，历史组 metadata 快照不变；
    `Workbench.progress` 输出计划/已完成/剩余组次与试次、按条件统计、实际条件顺序。
  - 断点恢复：`Workbench.open_block` 重新加载组状态与 IMU 文件追加续写，写入
    `workflow_resumed` 事件、`quality_log.interruptions`、metadata 技术异常与索引
    note 的中断恢复标记，明确中断期间数据缺失、不冒充连续采集。
- `session.py` / `storage.py` 扩展：支持时钟注入、`tool_name/mode/data_source`
  参数化（模拟质量日志标 `mode=simulated, data_source=simulated`）、已有文件追加打开
  （`CaptureStore.open_existing`）与 `load_resume_state`、`interruptions` 字段。
- `simulation_runner.py` + `scripts/run_simulation.py`：虚拟时钟与合成 100Hz/每通知 4 帧
  IMU 帧驱动完整流程，所有输出仅写 `data/simulation/` 并明确标注 SIMULATED。
- 测试 `tests/test_workflow.py`（18 项）与 `docs/Data_Dictionary.md` 第 8–17 节、
  `README.md` 第 6 节同步更新。

## 实际执行的命令与结果

1. 编译检查：`python -m compileall -q src scripts/run_simulation.py` → 通过。
2. 首次运行全部测试：`python -m unittest discover -s tests` → 42 项中 3 个失败 + 1 个
   tearDown 权限错误（均为测试本身问题，非核心逻辑错误）：
   - “未标记落地时不能释放”断言与设计不符：落地标记是可选辅助标记，未标记时允许放行
     并在备注说明；改为验证重复点击 `confirm_ready` 被拒绝。
   - 单次短片段测试未传 `distance_ratio=1.0/support_leg=L`，计算距离仍为 42.5；补正测试参数。
   - `assertIn(...) is False` 写法错误，改为 `assertNotIn`。
   - 失败测试提前退出导致 Windows 临时目录中 CSV 句柄未释放；修复测试同时在
     `open_block` 打开已结束组后自动关闭文件句柄，测试改用 `-W error::ResourceWarning`
     验证无泄漏。
3. 重新运行：`python -W error::ResourceWarning -m unittest discover -s tests` →
   **42 项全部通过**（阶段 1 的 24 项 + 阶段 2 的 18 项）。
4. 实际运行模拟演示：`python scripts/run_simulation.py`（输出 `data/simulation/`）：
   - `S01_B01` 正式 5 次：completed，5/5，完整事件序列含暂停/恢复、无落地标记备注、
     多项/未知/未填结果；
   - `S01_B02` 正式单次短片段：completed，1/1，人工实设距离 85.5 与计算值 85.0 均保留；
   - `S02_B01` 预实验紧急中止：emergency_aborted，0/5，保留 interrupted 试次与已采 IMU；
   - 三个组的 `video/` 均为空目录；模拟质量日志 `mode=simulated, data_source=simulated`；
   - 正式进度：计划 48 组/240 次，已完成 2 组/6 次，剩余 46 组/234 次；S01 实际条件顺序
     已记录（L 50% → R 100%）。
5. 检查 `data/`：真实 `data/formal`、`data/pilot` 未被模拟写入（仍不存在）；
   模拟数据全部位于 `data/simulation/`（含独立 `recording_index.csv`）。

## 阶段 2 验收覆盖情况

已用模拟数据证实：被试/条件输入校验、腿长×比例计算与实设值保留、重复组号防覆盖、
5 次流程、单次短片段流程、提前普通中止、紧急中止、空视频目录自动创建、无视频文件仍
继续下一组、全局拍摄顺序持久化（重启后继续）、重新打开程序后恢复进度与未完成组
断点续接（IMU CSV 连续追加 + 中断标记）、事件与试次/错误码对应、模拟数据独立且明确
标记、修改被试不改变历史组参数快照。

## 尚未完成 / 下一步

- **阶段 3 中文 PySide6 桌面工作台尚未开始**：需要接入本阶段核心引擎、真实 BLE 采集、
  大字提示、按钮状态限制、实时曲线预览、提示音开关等界面功能，再用真机完成完整
  预实验组联调（阶段 4）。按分阶段要求，等用户确认后再开始阶段 3。
- 真实采集的 `data/recording_index.csv` 与 `data/pilot|formal` 将在阶段 3 GUI 首次
  创建真实组时生成。
- 真机 Ctrl+C 手动停止路径仍未在真机验证。

## 阶段 2 复现命令

```powershell
cd e:\yzy\BalanceCollector
python -m unittest discover -s tests -v
python scripts/run_simulation.py
```

查看结果：`data/simulation/recording_index.csv` 及
`data/simulation/formal/S01/S01_B01/` 下的 `metadata.json / events.csv / trials.csv /
video_manifest.json / imu/`；字段说明见 `docs/Data_Dictionary.md` 第 8–17 节。

---

# 阶段 3：中文桌面工作台（PySide6）（2026-12-17）

## 已实现内容

- `src/balance_collector/ble_worker.py`：独立 asyncio 线程运行 BLE 扫描/连接/订阅/
  断开与速率配置指令，通过 Qt 信号把设备列表、连接成功/失败、通知数据、意外断连
  传回界面线程，不阻塞 GUI；连接前在超时内重复扫描定位地址，不按名称自动连接；
  多个候选特征时支持高级选项填写 notify/write UUID。
- `src/balance_collector/gui.py`：`MainWindow` 中文工作台：
  - 顶部：真实/模拟模式标识、IMU 连接状态（绿/红）、实时有效样本数/通知数/解析
    异常数、实测速率、本组时长、文件保存状态。
  - 左侧：运行模式切换（真实 IMU / 模拟模式 SIMULATED，模拟只写
    `data/simulation/`）、IMU 扫描/选择/连接/断开与速率配置、设备状态详情、被试
    信息录入与保存、实验条件/距离计算与实设距离/每组次数、视频设置、IMU 佩戴备注、
    创建新组按钮。
  - 中央：大字号当前指令（默认 42pt，可调 24–72pt，F11 全屏/Esc 退出）、倒计时/
    暂停/断连提示条、多项本次情况复选框+备注、按状态启用的流程按钮（开始采集本组、
    视频已开始、开始同步动作已完成、结束同步动作已完成、视频已停止、已准备好、确认
    落地、可以放脚休息、强制放行、结束本次并保存情况、下一次动作、暂停/恢复、中止
    本组、紧急中止）。
  - 右侧：最近九轴数值与 |a|、可选通道实时原始曲线（约 5Hz 刷新，不影响原始记录）、
    提示音开关/音量与内存 WAV 提示音、拍摄顺序号/IMU 保存目录/空视频目录、打开本组
    目录、本组实验备注（保存到 metadata 的 experiment_notes）。
  - 每 1 秒后台定时 flush IMU 数据与质量日志；文件写入错误中文提示；意外 BLE 断连
    自动 `workflow.mark_ble_disconnect`（写 `ble_disconnect` 事件、quality_log 断连
    与长间隔、metadata 技术异常、索引备注，并自动暂停）；重连写 `ble_reconnect` 并
    保持暂停，需记录者确认后手动恢复，不把数据冒充连续采集。
  - 模拟模式用 QTimer 40ms 注入合成 100Hz/每通知 4 帧数据，复用同一套流程/界面/
    保存逻辑，所有模拟标记清晰且目录隔离。
- `workbench_gui.py`：桌面工作台入口。
- `启动工作台.bat`：双击即可打开（自动定位本机 conda pythonw/python，找不到时回退
  PATH 中 pythonw/python）。
- `workflow.py` 增补：`Workbench.save_subject`、`BlockWorkflow.mark_ble_disconnect`、
  `mark_ble_reconnect`、`add_experiment_note`、`landing_marked` 等界面调用方法；
  `session.py` 模拟模式速率说明完善。
- `tests/test_gui.py`：3 项离屏 GUI 冒烟测试（不弹窗、不连真实蓝牙）。
- 文档更新：`README.md` 第 7 节（打开/连接/断开/操作流程/模拟模式）、
  `docs/Data_Dictionary.md` metadata `experiment_notes` 与 `ble_disconnect`/
  `ble_reconnect` 事件说明、`requirements.txt` 加入 PySide6==6.8.3。

## 实际执行的命令与结果

1. `python -m compileall -q src workbench_gui.py scripts` → 通过。
2. 离屏实例化 `MainWindow` 冒烟 → 窗口创建/显示/关闭正常；修复了 `BleWorker.shutdown`
   重复调用产生的未等待 coroutine RuntimeWarning（增加只执行一次保护）。
3. `QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -p "test_gui.py" -v`
   → 初次失败 1 项：测试预期“未标记落地时放脚按钮禁用”与核心设计（落地标记可选，
   未标记允许放行但备注“不能确认落地后满5秒”，界面提示条已说明）不一致；调整测试
   断言后 3 项全部通过（另修正测试打开 CSV 未关闭的资源警告）。
4. 全量测试：`QT_QPA_PLATFORM=offscreen python -W error::ResourceWarning -m unittest
   discover -s tests` → **45 项全部通过**（阶段 1: 24 + 阶段 2: 18 + GUI: 3）。
5. 真实设备 GUI 联调尝试（离屏驱动 MainWindow 点击“扫描设备”）：本次扫描 56 个
   设备中未出现 WT901BLE67，随后命令行两次 6 秒扫描也未发现 WT 广播（IMU 当时未在
   广播/可能已休眠或关闭），因此 **GUI 真实 BLE 连接/断开链路尚未在实机上完整验证**；
   阶段 1 命令行已验证同一 BLE 底层（IMUConnection）可连接、枚举 GATT、采集与配置。
   待用户保持 IMU 开机后再验证工作台“扫描→连接→采集→断开”。
6. 批处理启动验证：通过 PowerShell 调用 `启动工作台.bat` 与 `start_workbench.bat`
   均成功启动 pythonw GUI 进程（主窗口标题 “BalanceCollector 实验采集工作台”），
   验证后已停止测试进程；两个批处理内容相同，任一双击即可。
7. 用户实机反馈“扫描仅出现未知名称设备 69:C1:2C:30:91:65 (-54 dBm)，连接报多个
   notify 候选（9 个 UUID 含标准 GATT 2A05/2A19/2A2B）”：
   - 判断该设备不是 WT9011DCL-BT50（其广播名为 `WT901BLE67`，确以服务
     `0000ffe5-...` / notify `0000ffe4-...` 出现在之前实机扫描中）；那 9 个 UUID 属于
     其他设备，不应填写。
   - GUI 改进：扫描设备列表加占位项，未发现 WT 设备时不默认选中未知设备并给出明确
     提示；选择非 `[WT]` 设备时连接前弹出确认（默认 No）；扫描时长增至约 8 秒；
     多 notify 候选错误提示中文说明“该设备可能不是 IMU，不要乱填标准蓝牙 UUID，请
     唤醒 IMU 重新扫描”；`imu_client` 错误文案改为不依赖 CLI 参数的通用表述。
   - 新增 GUI 测试 `test_device_selection_prefers_wt_and_does_not_preselect_unknown`；
     全量测试 46 项通过。
8. 用户需求：熟悉练习/预实验不想录视频，避免与正式视频混淆。实现“本组不录像”
   （`BlockRequest.video_enabled`，仅 familiar/pilot 允许，formal 强制录像）：
   - 流程跳过 `video_start_cue`/`video_start_confirmed`/同步动作/`video_stop_cue` 等
     事件，开始后直接进入第 1 次准备；最后一次试次填写后自动写 `imu_recording_stop`
     并完成保存；`video_start_confirmed`/`video_stop_confirmed` 保持 false，metadata/
     manifest 记 `video_enabled=false`，索引 note 标“未录像（熟悉练习/预实验）”，
     `video/` 仍为空。
   - GUI 左侧新增“本组录制视频”复选框（选正式实验时强制勾选并禁用，预实验/熟悉
     练习可取消）；界面信息/提示同步显示“未录像”。
   - 新增 3 项核心测试 + 1 项 GUI 测试；全量测试 **50 项全部通过**。

## 状态与下一步（阶段 4）

- 已完成：GUI 代码、模拟模式全流程、真实模式逻辑/路径、BLE 后台线程、批处理文件、
  45 项自动化测试通过。
- 待现场验证：工作台连接真实 IMU（保持开机、看到顶部绿色“IMU 已连接：WT901BLE67”）、
  断连提示、用实际设备完成至少一组完整预实验并核对拍摄顺序、IMU 文件、空 video/
  目录和视频归档流程（阶段 4 真实联调）。
