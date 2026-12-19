# 成员二工作说明与数据交接文档

## 1. 这部分工作解决什么问题

成员二负责把一组实验中的 **视频、IMU、采集事件和人工事件标注**整理成成员三可以直接分析的数据。

本目录完成了以下工作：

1. 从正面和侧面视频中提取人体关键点。
2. 从关键点计算图像平面内的躯干姿态和运动变化。
3. 整理 IMU 加速度、角速度和姿态角。
4. 自动估计视频时间与 IMU 时间的对应关系，不要求实验时人工按同步键。
5. 把 B01 的人工事件标注转换为统一格式。
6. 按 B01 的标注规则，为全部正式试次生成自动事件表。
7. 输出质量信息，让后续分析知道哪些数据可靠、哪些数据需要复核。

当前数据范围是 `S01_B01` 到 `S01_B12`，共 12 组、24 个视频、60 个试次。最终事件表共 300 行，每个试次 5 个事件。

## 2. 成员三首先应该看什么

成员三主要使用下面两个文件：

### 首选文件

[manual_events_all.xlsx](manual_events_all.xlsx) 是最终事件表。`manual_events_all.csv` 是同内容的程序接口。

它已经把两种结果合并在一起：

- `source=manual`：B01 中由人工填写并保留的事件。
- `source=automatic`：其他试次按照同一套规则自动生成的事件。

### 逐帧运动数据

成员二结果统一放在本目录的 `results/<block_id>` 下，例如 `results/S01_B01`：

```text
S01_B01/
└─ results/S01_B01/
   ├─ pose_正面.csv
   ├─ pose_侧面.csv
   ├─ imu_processed.csv
   └─ quality.json
```

成员三应使用：

- `manual_events_all.xlsx`：确定每次试验的起跳、落地、稳定开始和释放时间。
- `pose_正面.csv`：读取正面视频关键点和视频帧对应的 IMU 时间。
- `pose_侧面.csv`：补充侧面观察结果，尤其用于判断身体前后运动和落地姿态。
- `imu_processed.csv`：计算 IMU 稳定性指标。
- `quality.json`：判断本组的同步和姿态识别质量。

不要直接把 `events.csv` 中的 `jump_cue` 当成真实起跳时刻。它只是采集程序发出的提示时间。真实起跳和落地以 `manual_events_all.xlsx` 为准。

## 3. 文件逐个说明

### 3.1 `manual_events.xlsx`

这是输入文件，里面是已经完成的 B01 人工标注。

字段含义：

- `block_id`：实验组编号，例如 `S01_B01`。
- `trial_id`：试次编号，例如 `S01_B01_T01`。
- `event_type`：事件类型。
- `frame`：人工确认的视频帧号，从 0 开始。
- `video_s`：按“分钟:秒钟:帧数”填写的时间。这里的第三段是帧数，不是秒的小数。
- `confidence`：人工判断是否清楚。
- `note`：人工备注。

例如 `00:15:13` 表示 0 分 15 秒 13 帧，按 30 fps 约等于 15.433 秒。

`frame` 是最重要的人工依据。`video_s` 主要用于检查帧号是否填写一致。

### 3.2 `member2.py`

这是成员二的统一整理入口，负责：

- 读取 `manual_events.xlsx`。
- 解释“分钟:秒钟:帧数”格式。
- 根据实际视频帧率计算视频秒数。
- 将人工事件映射到自动同步后的 IMU 时间。
- 输出 `member2_events.csv` 和 `member2_summary.csv`。
- 使用 `--process` 时调用视频和 IMU 处理流程重新生成逐帧结果。

环境：Python 3.11，先安装本目录 `requirements.txt`；双视频自动同步需要 ffmpeg（在 PATH 或用 `--ffmpeg` 指定）。

普通运行：

```powershell
python member2/member2.py
```

重新处理全部正式视频：

```powershell
python member2/member2.py --process --ffmpeg "ffmpeg.exe完整路径"
```

### 3.3 `pipeline.py`

这是视频和 IMU 的处理流程：

1. 读取组目录中的 `metadata.json`、视频和 `imu/imu_raw.csv`。
2. 用 MediaPipe Pose 提取人体关键点。
3. 计算髋中心、肩中心和躯干倾角。
4. 对同一蓝牙通知内的 IMU 帧按接收时间聚合。
5. 调用 `auto_sync.py` 自动估计两种数据的时间映射。
6. 把结果写入 `member2/results/<block_id>`。

程序不会修改原始视频、原始 IMU 或采集端的 `events.csv`、`trials.csv`。

### 3.4 `auto_sync.py`

这是自动同步核心。

正面视频的同步步骤：

1. 从视频关键点计算人体动作强度。
2. 从 IMU 计算角速度和加速度运动强度。
3. 在合理时间范围内寻找两条运动曲线的最大相关位置。
4. 输出视频时间到 IMU 时间的映射：

```text
imu_elapsed_s = imu_intercept_s + imu_s_per_video_s × video_s
```

侧面视频通常因为遮挡导致姿态识别率较低，所以使用：

1. 先用正面视频和 IMU 完成同步。
2. 再用正面和侧面视频的共同音轨估计两个视频的相对偏移。
3. 把侧面视频转换到同一 IMU 时间轴。

### 3.5 `auto_label.py`

这是自动事件标注脚本。它按照 B01 的事件定义，对所有正式试次生成：

- `takeoff`：起跳。
- `landing`：落地。
- `compensatory_step`：补偿落脚。
- `stable_start`：落地后连续稳定约 1 秒的起点。
- `release`：结束单脚保持、放下另一只脚。

它使用正面视频的姿态运动曲线和采集程序的提示时间缩小搜索范围，然后在对应窗口内寻找动作变化点。

注意：自动标注是可复现的初始结果，`source=automatic` 表示它不是人工真值。

### 3.6 `manual_events_all.xlsx` 与 `manual_events_all.csv`

这是交给成员三使用的最终事件表。

字段说明：

| 字段 | 含义 |
|---|---|
| `block_id` | 实验组编号 |
| `trial_id` | 试次编号 |
| `event_type` | 事件类型 |
| `frame` | 视频帧号，从 0 开始 |
| `video_s` | 相对视频开头的秒数 |
| `confidence` | 人工清晰度或自动置信度 |
| `note` | 事件判断说明 |
| `view` | 事件主要依据的视角，目前为正面 |
| `source` | `manual` 或 `automatic` |

成员三应按以下顺序使用事件：

```text
takeoff < landing <= stable_start < release
```

### 3.7 `member2_events.csv`

这是 B01 人工标注经过规范化后的 CSV，只包含当前人工填写的 B01 结果。

它适合检查人工标注转换是否正确；完整实验分析应优先使用 `manual_events_all.xlsx`。

### 3.8 `member2_summary.csv`

这是每组的简要质量汇总：

- `videos`：该组视频视角数量。
- `sync_reliable`：通过自动同步筛查的视角数。
- `manual_event_rows`：该组已有人工事件行数。
- `manual_trials`：该组已有人工标注的试次数。
- `min_pose_detection_rate`：该组两个视角中最低的姿态识别率。
- `max_imu_gap_s`：IMU 最大接收间隔。

这张表适合快速筛查，不用于替代逐帧数据。

## 4. `results/<block_id>` 中逐帧文件的字段

### 4.1 `pose_正面.csv` 和 `pose_侧面.csv`

主要字段：

- `frame`：视频帧号。
- `video_s`：视频相对时间。
- `pose_detected`：该帧是否成功检测人体，1 表示成功，0 表示失败。
- `*_x`、`*_y`：关键点的归一化图像坐标，不是厘米。
- `*_z`：模型估计的相对深度，不能直接当成真实距离。
- `*_visibility`：关键点可见性评分，低值表示遮挡或识别不稳定。
- `hip_center_x/y`：左右髋点的平均位置。
- `shoulder_center_x/y`：左右肩点的平均位置。
- `trunk_angle_deg`：图像平面内的躯干倾角。
- `aligned_imu_elapsed_s`：自动同步后，该视频帧对应的 IMU 接收时间。

当前逐帧处理使用了抽帧方式，部分视频不是每一帧都写入结果。因此：

- 成员三做整体趋势分析可以直接使用。
- 如果需要精确到单帧的起跳或落地，应以 `manual_events_all.xlsx` 的事件帧为主。
- 不要把 `trunk_angle_deg` 当作 IMU 的三维姿态角。

### 4.2 `imu_processed.csv`

主要字段：

- `imu_elapsed_s`：相对本组 IMU 记录开始的时间。
- `receive_monotonic_ns`：电脑接收到蓝牙通知的单调时间。
- `samples_in_notification`：同一蓝牙通知中聚合的原始帧数。
- `ax_g`、`ay_g`、`az_g`：三轴加速度，单位 g。
- `wx_deg_s`、`wy_deg_s`、`wz_deg_s`：三轴角速度，单位 °/s。
- `roll_deg`、`pitch_deg`、`yaw_deg`：设备输出的姿态角，单位度。
- `acc_norm_g`：加速度合成大小。
- `gyro_norm_deg_s`：角速度合成大小。

重要限制：IMU 的时间是电脑收到 BLE 通知的时间，不是传感器真实采样时间。一个通知内的多帧可能共享一个接收时刻，所以程序按通知接收时刻聚合，没有伪造逐帧采样时间。

## 5. `quality.json` 怎么判断数据能不能用

每个组的 `quality.json` 都记录了：

- `fps_nominal`：视频标称帧率。
- `frames_decoded`：实际解码出的帧数。
- `sampled_frames`：实际送入姿态识别的帧数。
- `pose_detected_frames`：成功识别的帧数。
- `duplicate_receive_times`：共享同一 IMU 接收时刻的额外帧数。
- `max_receive_gap_s`：IMU 最大接收间隔。
- `sync.method`：自动同步使用的方法。
- `sync.imu_intercept_s`：视频开头到 IMU 时间轴的偏移。
- `sync.imu_s_per_video_s`：视频时间轴和 IMU 时间轴的比例。
- `sync.correlation`：动作曲线匹配相关性。
- `sync.reliable`：是否通过当前自动筛查。

`reliable=true` 只表示匹配峰较清楚，不代表已经证明同步误差小于某个毫秒数。要做精确误差验证，需要从少量视频中人工核对同步动作。

## 6. 成员三建议的分析流程

### 第一步：按事件切分试次

使用 `manual_events_all.xlsx` 中同一个 `trial_id` 的事件：

- 从 `takeoff` 前约 1–2 秒开始取窗口。
- 以 `landing` 作为落地时刻。
- 以 `stable_start` 作为稳定阶段起点。
- 以 `release` 作为稳定阶段终点。

### 第二步：取 IMU 数据

根据事件的 `aligned_imu_elapsed_s`，在 `imu_processed.csv` 的 `imu_elapsed_s` 上取对应时间范围。

建议计算：

- 落地后角速度峰值。
- 落地后角速度绝对值积分。
- 加速度合成量偏离 1 g 的程度。
- 稳定阶段的角速度均方根。
- `roll_deg`、`pitch_deg` 的波动范围。
- 达到稳定阈值所需时间。

### 第三步：结合视频姿态

使用 `pose_正面.csv` 和 `pose_侧面.csv` 观察：

- 髋中心和肩中心的移动。
- 躯干倾角变化。
- 支撑脚、非支撑脚是否出现补偿落脚。
- 视频识别失败帧是否集中在关键事件附近。

### 第四步：按质量字段过滤或标记

不要静默删除低质量数据。建议把以下情况写进结果备注：

- `pose_detected=0` 集中在起跳或落地附近。
- `max_receive_gap_s` 较大。
- `sync.reliable=false`。
- `source=automatic` 且置信度较低。
- `outcomes` 中包含 `technical_issue`、`off_target` 或 `compensatory_step`。

## 7. 必须注意的限制

1. 自动事件表不是全部试次的人工真值。B01 是人工标注，其余试次是自动估计。
2. 自动事件的 `confidence` 是程序内部置信度，不是统计学置信区间。
3. 视频关键点是归一化图像坐标，没有做相机标定，不能直接计算真实厘米距离。
4. `aligned_imu_elapsed_s` 对应 IMU 通知接收时间，不是传感器实际采样时间。
5. 原始 `events.csv` 的 `jump_cue`、`release_cue` 是操作提示时间，不能代替真实动作事件。
6. 侧面视频姿态识别率通常低于正面视频，侧面结果应结合正面和原视频复核。
7. 如果要在报告中声称“自动同步误差为多少毫秒”，必须额外做人工核验并计算误差分布，当前文件不能直接支持这个结论。

## 8. 当前交付结论

原始采集文件仍在 `data/formal`，这里只保存成员二派生结果；成员二文件没有混入成员一的原始数据目录。

成员二已经完成：

- 12 组正式数据的双视角姿态提取。
- 12 组正式数据的 IMU 预处理。
- 24 个视频视角的自动同步映射。
- B01 5 个试次的人工事件规范化。
- 全部 60 个试次、300 条事件的自动事件表。
- 每组同步和识别质量报告。

成员三拿到本目录后，优先读取 `manual_events_all.xlsx`、各组 `member2/results/<block_id>/imu_processed.csv`、`pose_正面.csv`、`pose_侧面.csv` 和 `quality.json`，即可继续做动态平衡指标、稳定性评价和结果可视化。


运行 `auto_label.py` 会更新 CSV，并保留 B01 的人工标注；Excel 版本是交付快照，若要重新导出 XLSX，需将该 CSV 导入 Excel 并另存为 XLSX。
