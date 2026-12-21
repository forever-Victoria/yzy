# 实验采集工作台

在 `BalanceCollector/member1/` 下运行 `python -m pip install -r requirements.txt` 安装依赖。

- 桌面采集：双击 `启动工作台.bat` 或运行 `python workbench_gui.py`。
- 传感器调试：`python imu_test.py --help`。
- 模拟采集：`python scripts/run_simulation.py`。

数据保存在 `BalanceCollector/data/`，字段见[采集数据字典](docs/Data_Dictionary.md)。
