# 采集数据字典

## 文件与关联键

路径相对 `BalanceCollector/data/`。CSV 和 JSON 使用 UTF-8，缺失值分别为空字段和 `null`。

| 路径 | 内容 |
|---|---|
| `recording_index.csv` | 每组一行，按 `block_id` 关联 |
| `formal/<subject_id>/subject.json` | 被试信息 |
| `formal/<subject_id>/<block_id>/` | 正式组目录，以下文件均相对该目录 |
| `metadata.json`、`video_manifest.json` | 组信息、视频索引 |
| `trials.csv`、`events.csv` | 按 `block_id` 和 `trial_id` 关联，组级事件的 `trial_id` 为空 |
| `imu/imu_raw.csv`、`imu/imu_notifications.csv` | 组内按 `notification_id` 多对一关联 |
| `imu/quality_log.json` | 接收时间基准与质量统计 |
| `video/正面/<block_id>_正面.mp4`、`video/侧面/<block_id>_侧面.mp4` | 双视角原视频 |

练习和预实验位于 `pilot/`，模拟数据位于 `simulation/`，独立调试数据位于 `imu_test/`。

## 时间与单位

- 组内 IMU 相对秒数为 `(receive_monotonic_ns - quality_log.start.monotonic_ns) / 1e9`，与 `events.csv` 的 `elapsed_s` 共用时间原点。纳秒时间戳先按整数相减。
- 同一蓝牙通知内的样本共享电脑接收时间，按 `sample_id` 排序。接收时间不代表传感器采样时刻。
- `*_cue` 为提示时间，`landing_operator_mark` 为人工粗标。视频帧时间需单独对齐。
- `_ns` 纳秒，`_ms` 毫秒，`_s` 秒，`_hz` 赫兹，`_cm` 厘米。UTC 时间采用 ISO 8601。

## `recording_index.csv`

| 字段 | 含义 |
|---|---|
| `recording_order` | 全局拍摄顺序号 |
| `subject_id`、`block_id` | 被试编号、组编号，如 `S01`、`S01_B01` |
| `collection_type` | `familiar` 练习、`pilot` 预实验、`formal` 正式 |
| `support_leg`、`distance_ratio`、`target_distance_cm` | 支撑腿（`L` 左、`R` 右）、目标距离占腿长的比例、目标距离 |
| `video_dir`、`imu_dir` | 工作区相对路径 |
| `video_start_confirmed`、`video_stop_confirmed` | 开始、停止录像的记录标志 |
| `status` | `created` 已创建、`recording` 采集中、`completed` 已结束、`aborted` 中止、`emergency_aborted` 紧急中止 |
| `data_source` | `real_device` 真实设备、`simulated` 模拟 |
| `expected_trials`、`completed_trials` | 预计、已记录的试次数 |
| `created_utc`、`updated_utc`、`note` | 创建时间、更新时间、备注 |

## `subject.json` 与 `metadata.json`

同名字段沿用全局索引定义。

| 字段 | 含义 |
|---|---|
| `schema_version`、`software_version`、`is_simulation` | 数据格式版本、软件版本、模拟标志 |
| `height_cm`、`left_leg_cm`、`right_leg_cm` | 身高、左腿长、右腿长 |
| `dominant_leg`、`footwear`、`notes` | 优势腿（`left`、`right`、`unknown`）、鞋类、备注 |
| `subject_snapshot` | 组内被试信息快照 |
| `collection_type_label`、`collection_dir` | 采集类型名称、所在目录 |
| `leg_length_cm`、`calculated_target_distance_cm` | 支撑腿长、腿长乘以 `distance_ratio` 的计算值 |
| `actual_set_distance_cm`、`target_distance_source` | 实设距离；目标距离优先取实设值（`manual_input`），否则取计算值（`calculated`） |
| `plan_reference`、`actual_condition_order` | 计划快照、实际组序列表 |
| `imu` | 设备、佩戴方向 `wear_orientation_note`、速率、实测统计和中断次数 `interruption_count` |
| `video_dir_relative_to_block` | 相对组目录的视频路径 |
| `created`、`start`、`end` | 创建、采集开始、结束时间，含 `monotonic_ns`、`utc`，结束另含 `elapsed_s` |
| `workflow`、`event_refs` | 流程状态、系统事件引用 |
| `operator_note`、`experiment_notes` | 组备注、带时间的追加备注 |
| `technical_anomalies`、`interruptions` | 技术异常、中断记录 |
| `abort_reason`、`abort_type` | 中止原因、类型（`normal` 或 `emergency`） |

## `events.csv`

| 字段 | 含义 |
|---|---|
| `event_id` | 组内事件编号，和 `block_id` 共同定位事件 |
| `event_type`、`note` | 事件代码、备注 |
| `monotonic_ns`、`utc_time`、`elapsed_s` | 单调时间、UTC 时间、组内相对时间 |
| `event_class` | `system` 系统、`cue` 提示、`operator` 操作、`operator_mark` 人工标记、`flow` 流程 |

| 事件代码 | 含义 |
|---|---|
| `imu_recording_start`、`imu_recording_stop` | IMU 开始、停止记录 |
| `video_start_cue`、`video_stop_cue` | 录像开始、停止提示 |
| `video_start_confirmed`、`video_stop_confirmed` | 录像开始、停止操作记录 |
| `sync_start_cue`、`sync_end_cue` | 组首、组尾同步提示 |
| `sync_start_confirmed`、`sync_end_confirmed` | 组首、组尾同步操作记录 |
| `ready_cue`、`jump_cue`、`release_cue` | 准备、起跳、解除保持提示 |
| `landing_operator_mark`、`trial_end`、`rest_start` | 落地粗标、试次结束、休息开始 |
| `pause`、`resume`、`abort` | 暂停、恢复、中止 |
| `ble_disconnect`、`ble_reconnect`、`workflow_resumed` | 蓝牙断开、重连、断点续接 |

## `trials.csv`

| 列名 | 说明 |
|---|---|
| `trial_id` | `<block_id>_T<两位序号>`。 |
| `block_id` / `trial_index` | 组 ID；组内 1 开始序号。 |
| `support_leg` / `distance_ratio` / `target_distance_cm` | 本组条件（起跳落地腿、距离比例、目标距离）。 |
| `outcomes` | 结果代码，多项以分号分隔，空值表示未填写 |
| `operator_note` | 试次备注 |
| `trial_state` | `completed` 已记录、`interrupted` 中断 |
| `ready_cue_event_id` / `ready_cue_monotonic_ns` | 对应准备提示事件 ID 与时间。 |
| `jump_cue_event_id` / `jump_cue_monotonic_ns` | 对应跳跃提示事件。 |
| `landing_mark_event_id` / `landing_mark_monotonic_ns` | 可选人工落地标记事件；未标记为空字符串（不是真实落地标签）。 |
| `release_cue_event_id` / `release_cue_monotonic_ns` | 放脚/休息提示事件。 |
| `trial_end_event_id` / `trial_end_monotonic_ns` | 本次结果填写完成事件；中断试次为空。 |

| 结果代码 | 含义 |
|---|---|
| `normal_complete` | 正常完成 |
| `compensatory_step` | 补偿落脚 |
| `off_target` | 偏离目标 |
| `not_completed` | 未完成 |
| `technical_issue` | 技术异常 |
| `other` | 其他 |
| `unknown` | 未知 |

## `video_manifest.json`

| 字段 | 含义 |
|---|---|
| `video_dir`、`video_dir_workspace_relative` | 相对组目录、相对工作区的视频路径 |
| `video_enabled` | 录像启用标志 |
| `video_settings` | `device` 设备、`resolution` 分辨率、`nominal_fps` 标称帧率、`source` 来源、`note` 备注 |
| `event_links` | 按事件代码索引的 `event_id`、`monotonic_ns`、`utc_time` |

## `imu/imu_raw.csv`

| 字段 | 含义 |
|---|---|
| `sample_id` | 组内有效样本序号，从 1 开始 |
| `notification_id` | 收齐本帧的通知编号，从 1 开始 |
| `frame_index_in_notification` | 通知内运动帧序号，从 0 开始 |
| `receive_monotonic_ns`、`receive_utc` | 通知接收单调时间、UTC 时间 |
| `ax_g`、`ay_g`、`az_g` | X、Y、Z 轴加速度（g） |
| `wx_deg_s`、`wy_deg_s`、`wz_deg_s` | X、Y、Z 轴角速度（°/s） |
| `roll_deg`、`pitch_deg`、`yaw_deg` | 横滚角、俯仰角、偏航角（°） |

## `imu/imu_notifications.csv`

每行一条蓝牙通知。`notification_id`、`receive_monotonic_ns`、`receive_utc` 同上。`byte_length` 为字节数，`hex_data` 为十六进制原始数据。

## `imu/quality_log.json`

| 字段 | 含义 |
|---|---|
| `tool`、`session_id`、`mode` | 采集工具、会话标识、模式（`real_ble` 或 `simulated`） |
| `status`、`is_final`、`stop_note` | 会话状态、是否最终记录、停止原因 |
| `device` | `name` 名称、`address` 地址、`notify_uuid` 通知特征、`write_uuid` 写入特征 |
| `rate_configuration` | `configured_rate_hz` 配置频率、`source` 来源、`note` 备注 |
| `start`、`end`、`duration_s` | 起止时间（`monotonic_ns`、`utc`、`elapsed_s`）和总时长 |
| `disconnects`、`interruptions` | 断连与中断列表，含 `monotonic_ns`、`utc_time`、`elapsed_s`、`note` |
| `commands` | 指令记录，含 `purpose`、`hex`、`success`、`error`、发送时间和 `before_recording_start` 标志 |
| `time_base_note`、`rate_note` | 时间基准、速率说明 |

### `counts` 计数

| 字段 | 说明 |
|---|---|
| `notifications` | 实际收到的 BLE 通知数。 |
| `valid_samples` | 成功解析的 `0x55 0x61` 运动样本数。 |
| `register_frames` | 识别到的 `0x55 0x71` 寄存器回读帧数（不计入运动样本）。 |
| `parse_anomalies` | 解析异常条数（等于 `parse_anomalies` 数组长度）。 |
| `notification_bytes` | 收到的通知原始字节总数。 |
| `sample_rows_written` | 已写入 `imu_raw.csv` 的数据行数（不含表头）。 |
| `notification_rows_written` | 已写入 `imu_notifications.csv` 的数据行数（不含表头）。 |

### `measured` 接收统计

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

### `parse_anomalies` 解析异常

| 字段 | 说明 |
|---|---|
| `sequence` | 异常序号，从 1 开始。 |
| `notification_id` | 触发/结束时所在通知编号；若在 `finish()` 收尾时才发现残留，则为 `null`。 |
| `anomaly_type` | 见下表。 |
| `stream_offset` | 异常字节在整个字节流中的起始绝对偏移（从 0 开始，按解析器消费的字节计）。 |
| `receive_monotonic_ns` / `utc_time` / `elapsed_s` | 记录异常时的接收/处理时间。 |
| `detail` | 中文说明。 |
| `data_hex` | 相关原始字节 HEX；超过 256 字节时截断并注明原始长度。 |

| 值 | 含义 |
|---|---|
| `unexpected_bytes` | 包头之外/帧之间出现无法识别的字节，已跳过（记录跳过字节的 HEX）。 |
| `unknown_flag` | 收到 `0x55` 但后续标志位既不是 `0x61` 也不是 `0x71`（只跳过该 `0x55` 继续寻找包头）。 |
| `incomplete_frame` | 采集结束时缓冲区中有以 `0x55 0x61` 或 `0x55 0x71` 开头但不足 20 字节的残留帧，已丢弃且不生成样本。 |
| `incomplete_header` | 采集结束时残留单个 `0x55`。 |
| `empty_notification` | 收到 0 字节的 BLE 通知。 |
| `invalid_register_frame` | `0x55 0x71` 寄存器回读帧长度异常（保留定义，正常 20 字节）。 |
