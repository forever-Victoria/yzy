# 数据字典（Data Dictionary）

本文件说明 `BalanceCollector` 当前阶段（阶段 1：IMU 独立调试工具）输出文件的字段、
单位、时间基准、异常/缺失值处理及文件之间的关联关系。

> 阶段 2–3 的工作台数据（`metadata.json`、`events.csv`、`trials.csv`、
> `video_manifest.json`、`recording_index.csv`、`pilot/`、`formal/` 等）尚未开始
> 实现；后续会在本文件补充相应说明。

## 1. 阶段 1 输出目录与文件

每次真实设备采集在 `data/imu_test/<UTC时间戳>/`（或 `--out` 指定目录）下生成：

```text
data/imu_test/
  20261217T060000Z/
    imu_raw.csv             # 解析后的原始运动数据
    imu_notifications.csv   # 原始 BLE 通知（编号、接收时间、字节数、HEX）
    quality_log.json        # 采集配置、统计、异常、断连、指令记录
```

- `data/imu_test/` 只存放**真实设备**的独立调试测试数据，不作为正式实验数据集。
- `data/simulation/` 预留给阶段 2 的模拟数据，与真实数据完全分开。
- 每次采集创建**全新的**目录（默认按 UTC 时间戳命名并自动避免重名；`--out` 指定
  已存在路径时直接报错退出），文件以独占方式创建，不覆盖已有文件。

## 2. 时间基准

| 字段 | 含义 |
|---|---|
| `receive_monotonic_ns` | 电脑 `time.monotonic_ns()` 单调时钟，单位纳秒。同一次采集中所有通知、样本、事件共用同一单调时钟，可计算相对间隔；**跨程序重启不可比较**，不能当作绝对时间或跨重启的全局时间。 |
| `receive_utc` | 收到通知时记录的 UTC 时间，ISO-8601 带时区偏移，微秒精度，例如 `2026-12-17T06:00:01.123456+00:00`。用于追踪真实日期。系统时间调整可能使它不单调，排序/差值计算请以 `receive_monotonic_ns` 为准。 |
| `elapsed_s`（质量日志/事件） | 相对本次采集会话 `start.monotonic_ns` 的秒数，保留 6 位小数。 |

**重要说明：**

- `receive_*` 是**电脑端收到 BLE 通知的时间**，不是传感器真实采样时间。
- 一个 BLE 通知包含多帧时，这些帧在 `imu_raw.csv` 中拥有相同的接收时间。
- 阶段 1 不做重采样，也不按设定频率反推"采样时间"。
- 协议默认帧没有样本序号，因此无法计算精确传输丢包率；`measured` 中的速率是按
  相邻有效样本接收时间差估算的接收速率。

## 3. `imu_raw.csv`

CSV，UTF-8 编码，首行表头。每行对应一个成功解析的 `0x55 0x61` 默认运动帧；
解析异常不会写入本文件，也不会用假数据填补（详见 `quality_log.json`）。

| 列名 | 类型 | 单位 | 说明 |
|---|---|---|---|
| `sample_id` | 整数 | — | 本次会话内从 1 开始连续递增的有效样本编号。 |
| `notification_id` | 整数 | — | 使该帧得以**完整收齐**的 BLE 通知编号（从 1 开始，对应 `imu_notifications.csv`）。若帧跨多个通知拆包，记录收齐它的后一个通知编号。 |
| `receive_monotonic_ns` | 整数 | ns | 上述通知的接收单调时间。同一通知内多帧相同；跨通知拆包的帧使用收齐时通知的接收时间。 |
| `receive_utc` | 字符串 | UTC | 上述通知的接收 UTC 时间（ISO-8601）。 |
| `ax_g`, `ay_g`, `az_g` | 浮点数 | g | 三轴加速度，保留 6 位小数。换算：`raw / 32768 * 16`，`raw` 为对应轴的小端有符号 int16。 |
| `wx_deg_s`, `wy_deg_s`, `wz_deg_s` | 浮点数 | deg/s | 三轴角速度，保留 6 位小数。换算：`raw / 32768 * 2000`。各轴使用各自的低/高字节（资料中 WY、WZ 公式疑似复制 WX 字节，未按错误公式实现）。 |
| `roll_deg`, `pitch_deg`, `yaw_deg` | 浮点数 | deg | 三个姿态角，保留 6 位小数。换算：`raw / 32768 * 180`。Roll 对应 X 轴、Pitch 对应 Y 轴、Yaw 对应 Z 轴。 |
| `frame_index_in_notification` | 整数 | — | 本帧在"同一通知内完成的运动帧"中的 0 开始序号（同一通知多帧时为 0,1,2,…；单帧通知为 0）。 |

字段字节顺序：包头 `0x55`、标志 `0x61`，随后按 Ax, Ay, Az, Wx, Wy, Wz, Roll,
Pitch, Yaw 顺序共 9 个小端有符号 int16（低字节在前，高字节在后）。

量化分辨率（取自产品规格书）：加速度约 0.0005 g/LSB，角速度约 0.061 (°/s)/LSB，
姿态角约 0.0055 °/LSB。写入 CSV 的 6 位小数只是格式精度，不代表测量精度。

## 4. `imu_notifications.csv`

CSV，UTF-8 编码。每次收到的 BLE 通知一行（包括无法解析出运动帧的通知，保证原始
数据完整留存）。

| 列名 | 类型 | 说明 |
|---|---|---|
| `notification_id` | 整数 | 本次会话内从 1 开始连续递增的通知编号。 |
| `receive_monotonic_ns` | 整数 | 通知到达时的电脑单调时钟（ns）。 |
| `receive_utc` | 字符串 | 通知到达时的 UTC 时间（ISO-8601）。 |
| `byte_length` | 整数 | 该通知的原始字节数。 |
| `hex_data` | 字符串 | 通知完整原始字节的大写 HEX，字节间以单个空格分隔，例如 `55 61 00 40 ...`。 |

## 5. `quality_log.json`

UTF-8 JSON。采集期间约每秒更新一次中间快照（`is_final: false`），结束时写入最终
版本（`is_final: true`）；写入采用临时文件替换方式，避免半截 JSON。

### 5.1 顶层字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `schema_version` | 字符串 | 本阶段为 `"1.0"`。 |
| `tool` | 字符串 | 固定 `"BalanceCollector imu_test"`。 |
| `software_version` | 字符串 | 程序版本，本阶段为 `"0.1.0"`。 |
| `session_id` | 字符串 | 会话标识，等于输出目录名。 |
| `mode` | 字符串 | 采集模式；本阶段真实设备为 `"real_ble"`。 |
| `data_source` | 字符串 | `"real_device"`，与模拟数据区分。 |
| `status` | 字符串 | `"active"`（采集中）、`"completed"`（达到设定时长）、`"stopped_by_user"`（用户手动停止）、`"disconnected"`（采集中 BLE 意外断开）、`"error"`（文件/订阅等错误）。 |
| `is_final` | 布尔 | 是否为采集结束后的最终质量日志。 |
| `stop_note` | 字符串或 `null` | 结束原因说明。 |
| `device` | 对象 | `name`、`address`（BLE 地址/标识）、`notify_uuid`、`write_uuid`（未发送指令时为 `null`）、`services`（连接时枚举到的服务与 characteristic UUID/属性列表，供追溯）。 |
| `rate_configuration` | 对象 | `configured_rate_hz`：本工具请求设置的速率；未发送指令时为 `null`。`source`：`"unchanged_device_default"` 或 `"command_sent"`。`note`：中文说明。**未发送指令时 `null` 表示未读取确认设备当前配置，不表示设备一定为默认值**；实际速率以 `measured` 为准。 |
| `start` | 对象 | 采集开始：`monotonic_ns`、`utc`、`elapsed_s`（0.0）。 |
| `end` | 对象或 `null` | 采集结束：`monotonic_ns`、`utc`、`elapsed_s`。中间快照为 `null`。 |
| `duration_s` | 浮点数或 `null` | 会话总时长（秒），按单调时钟计算。 |
| `counts` | 对象 | 计数，见 5.2。 |
| `measured` | 对象 | 实测统计，见 5.3。 |
| `parse_anomalies` | 数组 | 解析异常列表，见 5.4。 |
| `disconnects` | 数组 | 断连记录，见 5.5。 |
| `commands` | 数组 | 发送过的配置指令记录，见 5.6。 |
| `notes` | 数组 | 附加说明文本。 |
| `time_base_note` | 字符串 | 时间基准说明。 |
| `rate_note` | 字符串 | 速率与丢包率说明。 |

### 5.2 `counts`

| 字段 | 说明 |
|---|---|
| `notifications` | 实际收到的 BLE 通知数。 |
| `valid_samples` | 成功解析的 `0x55 0x61` 运动样本数。 |
| `register_frames` | 识别到的 `0x55 0x71` 寄存器回读帧数（不计入运动样本）。 |
| `parse_anomalies` | 解析异常条数（等于 `parse_anomalies` 数组长度）。 |
| `notification_bytes` | 收到的通知原始字节总数。 |
| `sample_rows_written` | 已写入 `imu_raw.csv` 的数据行数（不含表头）。 |
| `notification_rows_written` | 已写入 `imu_notifications.csv` 的数据行数（不含表头）。 |

### 5.3 `measured`

| 字段 | 说明 |
|---|---|
| `average_valid_sample_rate_hz` | 实测平均有效样本接收速率：`(有效样本数-1) / (末样本接收时间-首样本接收时间)`；有效样本少于 2 个时为 `null`。 |
| `average_valid_sample_interval_ms` | 实测平均相邻有效样本接收间隔（ms）；不足 2 个时为 `null`。 |
| `average_notification_rate_hz` | 实测平均通知接收速率（算法同上）；通知少于 2 个时为 `null`。 |
| `average_notification_interval_ms` | 实测平均通知间隔（ms）；不足 2 个时为 `null`。 |
| `valid_samples_per_notification` | 有效样本数 / 通知数；无通知时为 `null`。高频打包传输时大于 1。 |
| `max_notification_gap_s` | 相邻通知的最大接收间隔（秒）；少于 2 个通知时为 `null`。 |
| `max_valid_sample_gap_s` | 相邻有效样本的最大接收间隔（秒）；少于 2 个样本时为 `null`。 |
| `first_valid_sample_elapsed_s` / `last_valid_sample_elapsed_s` | 首/末有效样本相对会话开始的时刻（秒），无样本时为 `null`。 |
| `first_notification_elapsed_s` / `last_notification_elapsed_s` | 首/末通知相对会话开始的时刻（秒），无通知时为 `null`。 |
| `long_notification_gaps_threshold_s` | 长间隔判定阈值，默认 `1.0` 秒。 |
| `long_notification_gaps` | 达到或超过阈值的通知间隔列表，每项含 `previous_notification_id`、`notification_id`、`gap_start_monotonic_ns`、`gap_end_monotonic_ns`、`gap_start_elapsed_s`、`gap_end_elapsed_s`、`duration_s`。 |
| `total_duration_s` | 最终日志中包含，等于 `duration_s`（按单调时钟）。 |

### 5.4 `parse_anomalies`

每个解析异常一项，不静默丢弃、不生成假数据填补：

| 字段 | 说明 |
|---|---|
| `sequence` | 异常序号，从 1 开始。 |
| `notification_id` | 触发/结束时所在通知编号；若在 `finish()` 收尾时才发现残留，则为 `null`。 |
| `anomaly_type` | 见下表。 |
| `stream_offset` | 异常字节在整个字节流中的起始绝对偏移（从 0 开始，按解析器消费的字节计）。 |
| `receive_monotonic_ns` / `utc_time` / `elapsed_s` | 记录异常时的接收/处理时间。 |
| `detail` | 中文说明。 |
| `data_hex` | 相关原始字节 HEX；超过 256 字节时截断并注明原始长度。 |

`anomaly_type` 取值：

| 值 | 含义 |
|---|---|
| `unexpected_bytes` | 包头之外/帧之间出现无法识别的字节，已跳过（记录跳过字节的 HEX）。 |
| `unknown_flag` | 收到 `0x55` 但后续标志位既不是 `0x61` 也不是 `0x71`（只跳过该 `0x55` 继续寻找包头）。 |
| `incomplete_frame` | 采集结束时缓冲区中有以 `0x55 0x61` 或 `0x55 0x71` 开头但不足 20 字节的残留帧，已丢弃且不生成样本。 |
| `incomplete_header` | 采集结束时残留单个 `0x55`。 |
| `empty_notification` | 收到 0 字节的 BLE 通知。 |
| `invalid_register_frame` | `0x55 0x71` 寄存器回读帧长度异常（保留定义，正常 20 字节）。 |

### 5.5 `disconnects`

每项含 `monotonic_ns`、`utc_time`、`elapsed_s`、`note`。采集中 BLE 连接意外断开时
记录，并把会话状态标记为 `disconnected`；断开后缺失的数据保持缺失，不拼接、不冒充连续采集。

### 5.6 `commands`

每项含 `purpose`（目的，如"解锁"、"设置回传速率为 50 Hz"、"保存配置"）、`hex`
（发送字节的 HEX）、`success`（写入调用是否成功）、`error`（失败信息或 `null`）、
`monotonic_ns`、`utc_time`、`elapsed_s`、`before_recording_start`（是否在采集开始前
发送，此时 `elapsed_s` 可能为负）。仅在用户显式使用 `--set-rate` 时出现。

## 6. 文件关联与一致性

- `imu_raw.csv.notification_id` 指向 `imu_notifications.csv.notification_id`；
  每个样本的 `receive_monotonic_ns` / `receive_utc` 等于其收齐通知对应的时间。
- 同一通知完成多帧时，`frame_index_in_notification` 为 0,1,2,…；一个正常单帧
  通知内为 0。
- `quality_log.json.counts.sample_rows_written` 通常等于 `imu_raw.csv` 数据行数，
  `counts.notification_rows_written` 等于 `imu_notifications.csv` 数据行数
  （以最终关闭后的文件为准；若程序被强制终止，以磁盘上已 flush 的内容为准）。
- 解析异常只在 `quality_log.json` 中记录，不会破坏已有样本行。

## 7. 缺失值与异常约定

- JSON 中无法计算的值使用 `null`，不使用 0、空字符串或伪造时间补齐。
- CSV 中不写空值行；没有有效样本时不生成数据行（仅保留表头与通知/异常记录）。
- 设备默认帧没有校验和/样本序号；解析器无法区分"载荷中偶然出现的包头模式"与
  真正的失步帧，遇到异常只按上述规则记录与重同步，不保证能识别所有伪帧。
- 心率、温度、磁场等其他寄存器数据不在阶段 1 解析范围内。

---

# 阶段 2：实验采集工作台数据结构（阶段 3 桌面界面尚未实现）

阶段 2 增加了被试信息、实验条件、短视频分组、事件时间戳、试次记录、全局拍摄顺序、
断点恢复与明确标记的模拟流程。以下文件由核心引擎 `src/balance_collector/workflow.py`
与 `workspace.py` 生成（阶段 3 GUI 将调用同一核心）。

## 8. 工作区目录结构

真实数据工作区根目录为 `data/`（只在开始真实采集时创建 `recording_index.csv` 及各组目录）：

```text
data/
  recording_index.csv                 # 真实采集的全局拍摄顺序清单（跨被试/跨组）
  pilot/                              # 熟悉练习 familiar 与预实验 pilot（由 metadata 区分）
    S01/
      subject.json                    # 被试基本信息（最新值）
      S01_B01/
        metadata.json
        events.csv
        trials.csv
        video_manifest.json
        imu/
          imu_raw.csv
          imu_notifications.csv
          quality_log.json
        video/                        # 真正的空文件夹，不生成任何占位文件
  formal/                             # 正式实验
    S01/
      subject.json
      S01_B01/
        ...
```

模拟工作区为 `data/simulation/`，结构与上面相同（含自己的 `recording_index.csv`、
`pilot/`、`formal/`），与真实工作区**完全隔离**，不会写入 `data/formal` 或 `data/pilot`。
`data/imu_test/` 仍是阶段 1 真机独立调试数据。

创建组的顺序固定为：先建立组目录与 `imu/` 子目录，再建立真正的空 `video/` 目录；
`video/` 在录制期间和整组结束后都保持为空，程序不检查视频文件是否存在、不生成
占位 MP4、不等待或导入视频。

## 9. 组编号、拍摄顺序与防覆盖

- 组 ID 格式：`<subject_id>_B<两位序号>`（如 `S01_B01`）。序号在同一工作区、同一
  被试名下跨 `pilot/` 与 `formal/` 递增，同时参考 `recording_index.csv` 与磁盘已有
  目录，已存在或被占用的编号不会重用或覆盖。
- 全局拍摄顺序号 `recording_order` 在 `recording_index.csv` 中从 1 开始递增，
  持久化保存，程序重启后继续用 `当前最大序号 + 1`，不重置、不重用。
- 重新打开程序后再次写入同一工作区时，已完成组/试次、实际条件顺序、下一拍摄顺序号
  都从索引与元数据恢复。

## 10. `recording_index.csv`（全局拍摄顺序清单）

CSV，UTF-8。每次创建组即写入一行，后续状态更新原地原子替换（先写临时文件再替换）；
所有记录（练习、预实验、正式、中止、紧急中止、未实际开始录像的组）都保留。

| 列名 | 类型/取值 | 说明 |
|---|---|---|
| `recording_order` | 整数 | 全局拍摄顺序号，唯一、持久、不重用。 |
| `block_id` | 字符串 | 组 ID（如 `S01_B01`）。 |
| `subject_id` | 字符串 | 被试编号。 |
| `collection_type` | `familiar` / `pilot` / `formal` | 熟悉练习 / 预实验 / 正式实验。 |
| `support_leg` | `L` / `R` | 起跳/落地腿（同腿起跳、同腿落地）。 |
| `distance_ratio` | `0.5` / `0.75` / `1.0` | 目标距离对应的腿长比例。 |
| `target_distance_cm` | 浮点数 | 实际用于实验的目标距离（有实设值时取实设值，否则取计算值）。 |
| `video_dir` | 字符串 | 预建的空视频目录相对工作区根目录的路径，如 `formal/S01/S01_B01/video`。 |
| `video_start_confirmed` | `true` / `false` | 记录者是否已人工确认开始手机录像。 |
| `video_stop_confirmed` | `true` / `false` | 记录者是否已人工确认停止手机录像。 |
| `status` | 字符串 | `created`（已建组未开始 IMU/录像）、`recording`（采集中）、`completed`（正常完成）、`aborted`（正常中止）、`emergency_aborted`（紧急中止）。 |
| `note` | 字符串 | 备注（创建备注、中止原因、中断恢复技术异常标记等）。 |
| `data_source` | `real_device` / `simulated` | 真实设备或模拟工作区。 |
| `expected_trials` | 整数 | 本组预期次数。 |
| `completed_trials` | 整数 | 已正常记录结果的试次数（中断试次不计入）。 |
| `created_utc` / `updated_utc` | UTC 字符串 | 创建/最近更新时间。 |
| `imu_dir` | 字符串 | 本组 `imu/` 相对工作区根目录的路径。 |

说明：`video_dir` 对应的目录在组创建时已存在且为空；程序不检查也不记录视频实际文件名。
实际拍摄片段按人工确认开始录像的顺序核对；多录/漏录/重拍通过 `note` 说明。若
`video_start_confirmed=false` 而状态为 `aborted`，表示尚未实际开始录像即中止。若
`status=emergency_aborted` 且 `video_stop_confirmed=false`，录像是否停止由记录者手动
处理，清单如实标记未确认。

## 11. `subject.json`（被试基本信息）

位于 `pilot/<subject_id>/subject.json` 和/或 `formal/<subject_id>/subject.json`。
保存该被试的最新基本信息；**修改它不会改变历史组 `metadata.json` 里的参数快照**。

| 字段 | 说明 |
|---|---|
| `schema_version` | `1.0`。 |
| `data_source` / `is_simulation` | 真实/模拟标记。 |
| `subject_id` | 匿名编号（建议 S01–S04；仅字母数字下划线连字符，不含姓名）。 |
| `height_cm` | 身高（cm），校验范围 100–250。 |
| `left_leg_cm` / `right_leg_cm` | 左右腿长（cm，分别记录），校验范围 40–150 且不大于身高。 |
| `dominant_leg` | `left` / `right` / `unknown`。 |
| `footwear` / `notes` | 可选文本。 |
| `updated_utc` | 最近更新时间（UTC）。 |

## 12. `metadata.json`（每组元数据）

UTF-8 JSON，原子替换写入。每次状态变化/事件写入后更新。主要字段：

| 字段 | 说明 |
|---|---|
| `schema_version` / `software_version` | schema `1.0`；程序版本。 |
| `data_source` / `is_simulation` | `real_device`/`simulated`；模拟工作区为 `true`。 |
| `subject_id` / `block_id` / `recording_order` | 被试编号、唯一组 ID、全局拍摄顺序号。 |
| `collection_type` / `collection_type_label` / `collection_dir` | 采集类型代码/中文标签/存放目录（`familiar` 与 `pilot` 都存 `pilot/`）。 |
| `support_leg` | `L` / `R`。 |
| `leg_length_cm` | 条件所用腿长（cm，来自创建组时的被试快照）。 |
| `distance_ratio` | 距离比例 0.5/0.75/1.0。 |
| `calculated_target_distance_cm` | 腿长 × 比例的计算距离（cm，保留 2 位）。 |
| `actual_set_distance_cm` | 人工填写的实际布置距离；未填写为 `null`。 |
| `target_distance_cm` | 实际使用目标距离：有实设值用实设值，否则等于计算值。 |
| `target_distance_source` | `manual_input` 或 `calculated`。 |
| `expected_trials` | 预期次数（默认 5，可改为 1 或其他短组）。 |
| `completed_trials` | 已完成填写结果的试次数。 |
| `plan_reference` | 默认正式计划参考值（4 人×2 腿×3 距离×2 组×5 次；48 组/240 次等）。 |
| `actual_condition_order` | 该被试在当前工作区按 `recording_order` 实际执行/已创建的条件顺序（含 recording_order、block_id、collection_type、support_leg、distance_ratio、target_distance_cm、status）。程序不随机改变条件或距离，实际顺序记录在此处与索引中。 |
| `subject_snapshot` | 创建本组时的被试信息快照（之后修改 `subject.json` 不影响历史组）。 |
| `video_settings` | 视频设置：`device`、`resolution`、`nominal_fps`、`source`（`manual_input`/`not_provided`）、`note`。仅人工填写的标称参数，不是实测帧率或视频文件名。 |
| `video_enabled` | 布尔。`true` 为正常录像流程；`false` 仅允许熟悉练习/预实验（正式实验必须为 `true`），表示本组不录像：无视频/同步提示事件、试次完成即结束、`video_start_confirmed`/`video_stop_confirmed` 保持 `false`、索引 note 标“未录像（熟悉练习/预实验）”、`video/` 仍为空目录。旧版本文件没有该字段时按 `true` 处理。 |
| `imu` | IMU 配置：`device`（name/address/notify_uuid/write_uuid）、`configured_rate_hz`、`rate_configuration`、`wear_orientation_note`、`mode`、`data_source`；完成时 `measured` 写入实测摘要（valid_samples/notifications/parse_anomalies/average_valid_sample_rate_hz/max_notification_gap_s/long_notification_gaps/interruptions）；`interruption_count` 为中断恢复次数。 |
| `video_dir` / `video_dir_relative_to_block` / `imu_dir` | 目录相对路径。 |
| `video_start_confirmed` / `video_stop_confirmed` | 人工确认状态。 |
| `status` | 同索引状态：`created`/`recording`/`completed`/`aborted`/`emergency_aborted`。 |
| `operator_note` | 创建组时的初始备注（不随后续索引备注拼接改变）。 |
| `experiment_notes` | 阶段 3 GUI 右侧“本组实验备注”手动保存的记录，数组元素为 `{"utc": ..., "note": ...}`。 |
| `notes` / `technical_anomalies` / `interruptions` | 附加说明、技术异常（如紧急中止、程序重启中断恢复、真机 BLE 断连/重连及非连续采集标记）、中断记录。 |
| `abort_reason` / `abort_type` | 中止原因；`normal` 或 `emergency`；未中止为 `null`。 |
| `created` / `start` / `end` | 创建、开始 IMU 记录、结束时间对象，含 `monotonic_ns` 与 `utc`（结束含 `elapsed_s`）。 |
| `workflow` | 状态机持久化状态：`state`、`paused`、`current_trial_index`、`trial_events`（当前试次 ready/jump/landing/release 事件引用）、`rest_start_monotonic_ns`、`resumed_count`、`min_hold_after_landing_s`、`min_rest_s`。 |
| `event_refs` | 系统事件引用（`imu_recording_start`/`imu_recording_stop`/`workflow_resumed`）。 |

## 13. `events.csv`

CSV，UTF-8。组内每个事件追加一行并立即 flush。列：

`event_id, block_id, trial_id, event_type, monotonic_ns, utc_time, elapsed_s, note, event_class`

| 列 | 说明 |
|---|---|
| `event_id` | 组内唯一顺序编号，格式 `E0001` 递增，重启续接不重复。 |
| `block_id` / `trial_id` | 组 ID；试次级事件为 `<block_id>_T<两位序号>`，组级事件为空。 |
| `event_type` | 见下表。 |
| `monotonic_ns` | 同一组统一使用电脑同一单调时钟（`time.monotonic_ns()`；模拟时用虚拟单调时钟）。跨程序重启不能把单调时钟当全局绝对时间。 |
| `utc_time` | 对应 UTC 时间（ISO-8601）。 |
| `elapsed_s` | 相对本组 `imu_recording_start`（即 IMU 会话开始单调时间）的秒数，6 位小数；若组在 CREATED 状态直接中止，则相对创建时间。 |
| `note` | 说明文字；注明提示/确认/粗略标记的区别及异常说明。 |
| `event_class` | `system`（系统/流程事件）、`cue`（电脑提示）、`operator`（记录者确认/填写）、`operator_mark`（记录者粗略按键标记）、`flow`（流程推进如 rest_start）。 |

`event_type` 一览：

| 事件 | event_class | 含义 |
|---|---|---|
| `imu_recording_start` | system | 开始本组 IMU 原始记录；此后事件与 IMU 采用同一单调时钟基准。 |
| `video_start_cue` | cue | 电脑提示“请开始录制视频”。 |
| `video_start_confirmed` | operator | 记录者点击“视频已开始”（人工确认，不是视频第 0 帧）。 |
| `sync_start_cue` | cue | 提示开始同步动作（双脚站稳、前倾回正两次）。 |
| `sync_start_confirmed` | operator | 记录者确认开始同步动作完成。 |
| `ready_cue` | cue | 第 n 次试次“请准备”。 |
| `jump_cue` | cue | “请向前跳跃”。 |
| `landing_operator_mark` | operator_mark | 记录者按键的粗略落地标记（可选，绝不是精确落地接触时刻或真实落地标签）。 |
| `release_cue` | cue | “可以放脚，休息”；有落地标记时须距标记满默认 5 秒，否则强制放行会在 note 标注；无落地标记时 note 标注“不能确认落地后满5秒”。 |
| `trial_end` | operator | 记录者填写完本次情况，试次结果写入 `trials.csv`。 |
| `rest_start` | flow | 进入组内休息（每次之间默认建议约 10 秒，可延长，下一次由记录者确认）。 |
| `sync_end_cue` | cue | 结束同步动作提示。 |
| `sync_end_confirmed` | operator | 记录者确认结束同步动作完成。 |
| `video_stop_cue` | cue | 提示“请停止录制视频”。 |
| `video_stop_confirmed` | operator | 记录者点击“视频已停止”（人工确认，不是视频最后一帧）。 |
| `imu_recording_stop` | system | 停止本组 IMU 保存（正常结束、中止或紧急中止）。 |
| `pause` / `resume` | operator | 暂停/恢复流程推进；暂停期间 IMU（如仍在记录）继续接收保存，不静默丢弃。 |
| `abort` | operator | 中止事件，note 区分“中止”与“紧急中止”及原因。 |
| `ble_disconnect` | system | 阶段 3 GUI 真机采集期间 BLE 意外断开：同时 quality_log 记录断连/长间隔、metadata 技术异常、索引 note 标记，并自动暂停流程；恢复后不得无提示拼接。 |
| `ble_reconnect` | system | 断连后记录者重新连接 IMU：明确此前数据空缺仍保留，不把后续数据冒充连续采集；流程保持暂停直至记录者恢复。 |
| `workflow_resumed` | system | 程序重启后断点续接本组时写入；同时 quality_log 记录 `interruptions`、metadata 记录技术异常与索引 note 标记，明确数据并非连续采集。 |

所有提示（`*_cue`）与人工确认/标记（`*_confirmed`、`landing_operator_mark`、`trial_end`）
是不同事件类别；仅凭人工按键时间不能当作精确接触/视频帧时间。

## 14. `trials.csv`

CSV，UTF-8。每个正常完成填写的试次一行；中止时正在进行、尚未填写的试次也保留一行
（`trial_state=interrupted`，`outcomes` 留空）。

| 列名 | 说明 |
|---|---|
| `trial_id` | `<block_id>_T<两位序号>`。 |
| `block_id` / `trial_index` | 组 ID；组内 1 开始序号。 |
| `support_leg` / `distance_ratio` / `target_distance_cm` | 本组条件（起跳落地腿、距离比例、目标距离）。 |
| `outcomes` | 记录者填写的本次情况，允许**多项**，代码用 `;` 连接；未填为空白；显式未知为 `unknown`。代码见下表。**未达目标(off_target) 与补偿落脚(compensatory_step) 是两个独立可多选代码，不互相等同。** |
| `operator_note` | 记录者备注。 |
| `trial_state` | `completed`（正常填写）或 `interrupted`（中止时尚未完成填写）。 |
| `ready_cue_event_id` / `ready_cue_monotonic_ns` | 对应准备提示事件 ID 与时间。 |
| `jump_cue_event_id` / `jump_cue_monotonic_ns` | 对应跳跃提示事件。 |
| `landing_mark_event_id` / `landing_mark_monotonic_ns` | 可选人工落地标记事件；未标记为空字符串（不是真实落地标签）。 |
| `release_cue_event_id` / `release_cue_monotonic_ns` | 放脚/休息提示事件。 |
| `trial_end_event_id` / `trial_end_monotonic_ns` | 本次结果填写完成事件；中断试次为空。 |

`outcomes` 代码与中文：

| 代码 | 中文 |
|---|---|
| `normal_complete` | 正常完成 |
| `compensatory_step` | 补偿落脚 |
| `off_target` | 偏离目标 |
| `not_completed` | 未完成 |
| `technical_issue` | 技术异常 |
| `other` | 其他 |
| `unknown` | 未知 |

## 15. `video_manifest.json`

位于组根目录（不在空 `video/` 内），原子替换更新。只记录计划对应关系与人工确认：
`schema_version`、`data_source`、`is_simulation`、`block_id`、`recording_order`、`subject_id`、
`collection_type`、`video_dir`（相对组根目录固定为 `"video"`）、`video_dir_workspace_relative`、
`video_start_confirmed`、`video_stop_confirmed`、`video_enabled`、`video_settings`、`event_links`
（`video_start_cue`、`video_start_confirmed`、`sync_start_cue`、`sync_start_confirmed`、
`sync_end_cue`、`sync_end_confirmed`、`video_stop_cue`、`video_stop_confirmed` 的事件
ID/单调时间/UTC，未发生为 `null`）、`notes`。**不记录视频文件名、不记录导入成功状态、
不检查视频是否存在，也不需要日后更新此文件。**

## 16. 组内 `imu/` 文件（与阶段 1 相同 schema 的扩展）

`imu/imu_raw.csv`、`imu/imu_notifications.csv`、`imu/quality_log.json` 沿用阶段 1 的列与
字段，另补充：

- `tool`：工作台为 `"BalanceCollector workbench"`；阶段 1 命令行仍为 `"BalanceCollector imu_test"`。
- `mode`：`real_ble` 或 `simulated`；`data_source`：`real_device` 或 `simulated`（模拟
  工作区所有 IMU 文件明确标为模拟）。
- `status` 可为 `completed` / `aborted` / `emergency_aborted` / `stopped_by_user` / `disconnected` / `error` / `active`。
- `interruptions`：数组，记录程序重启续接等中断说明（每次记录 `monotonic_ns`、`utc_time`、`elapsed_s`、`note`）。续接时仍向原 CSV 追加，sample_id/notification_id 连续不重复，中断造成的数据空缺如实保留为长间隔记录，并在 metadata/索引/事件中标记，不冒充连续采集。
- 若程序异常退出后只 flush 了部分数据，续接以 CSV 实际已有行为准重建计数；无法恢复的未 flush 内容保持缺失。

## 17. 工作流状态与安全规则（默认流程）

状态顺序：`CREATED` → `AWAITING_VIDEO_START_CONFIRM` → `AWAITING_SYNC_START_CONFIRM` →
（`TRIAL_READY` → `TRIAL_JUMPING` → `TRIAL_RELEASE_PROMPTED` → `TRIAL_REST` → 下一试次循环，
最后一试次后）→ `AWAITING_SYNC_END_CONFIRM` → `AWAITING_VIDEO_STOP_CONFIRM` → `COMPLETED`。
任意未结束状态可 `abort`（普通中止 `ABORTED` / 紧急中止 `EMERGENCY_ABORTED`）。各状态只允许
对应动作，重复点击或顺序错误会被拒绝且不写事件（阶段 3 界面用大字提示 + 按钮状态限制）。

- 默认落地后保持至少 5 秒才允许发出“可以放脚，休息”；若超过未操作可延后。无落地标记
  或强制提前放行会在事件/试次备注中明确说明，不伪造“落地后满 5 秒”。
- 休息默认建议至少 10 秒，可延长；下一次由记录者确认。可配置 `min_hold_after_landing_s`、`min_rest_s`。
- 暂停只暂停流程推进；IMU 通知仍继续写入。紧急中止直接停止当前动作与数据记录，保留
  已采数据、原因与未完成状态，不要求完成剩余同步动作。
- 模拟数据与真实数据通过独立工作区目录、`data_source`/`is_simulation` 字段、`mode` 字段
  多重区分；模拟不会写入真实 `data/formal`、`data/pilot` 或真实 `data/recording_index.csv`。
