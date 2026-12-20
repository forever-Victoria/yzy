# 成员三：动态平衡指标与模态分析

## 工作内容

成员三读取成员二输出，不修改 `member2/` 原始事件与处理结果。算法入口为
`balance_viewer/backend/app/services/metrics.py`；批处理与分析脚本放在 `member3/`。

## 运行顺序

在 PowerShell 中进入项目目录并设置数据根目录：

```powershell
$env:BALANCE_DATA_ROOT = 'D:\yzy-main\yzy-main\BalanceCollector'
$py = 'C:\Users\66233\AppData\Local\Programs\Python\Python313\python.exe'
& $py 'D:\yzy-main\yzy-main\BalanceCollector\member3\run_analysis.py'
& $py 'D:\yzy-main\yzy-main\BalanceCollector\member3\run_vision_analysis.py'
& $py 'D:\yzy-main\yzy-main\BalanceCollector\member3\combine_modalities.py'
& $py 'D:\yzy-main\yzy-main\BalanceCollector\member3\analyze_results.py'
& $py 'D:\yzy-main\yzy-main\BalanceCollector\member3\compare_modalities.py'
```

分析作图需要 `matplotlib`。若缺少依赖，可运行 `& $py -m pip install matplotlib`。

## 主要输出

- `results/per_trial_metrics.csv`：逐试次 IMU 指标与预警结果。
- `results/visual_metrics.csv`：逐试次正面视觉特征。
- `results/combined_modalities.csv`：按组号和试次号合并的 IMU/视觉特征。
- `results/condition_summary.csv`、`condition_comparison.png`：按腿和目标距离的描述统计及图表。
- `results/modality_scores.csv`、`modality_comparison.csv`、`modality_comparison.png`：仅 IMU、仅视觉、融合特征的探索性描述比较。
- `results/analysis_notes.md`、`results/modality_comparison_notes.md`：报告可用的阶段性说明。

## 解释限制

当前分析覆盖 S01 的 60 个试次，补偿落脚正例只有 1 个，不能可靠估计预测准确率或比较预测模型优劣。非 B01 事件大多为自动标注。视觉髋部坐标为归一化图像坐标，不代表厘米。模态分数是本样本内标准化后的描述性分数，不是临床风险或已验证预测概率。

网页界面、交互和 API 展示由成员四负责；成员三交付算法、表格、图表和方法说明。
