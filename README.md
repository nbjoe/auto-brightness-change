# Auto Brightness Change

面向 Windows 笔记本内屏的自动亮度调节项目。当前处于开题阶段，仓库包含开题大纲、共享接口、契约测试和实验笔记本，尚无可运行版本。

[阅读开发大纲](docs/开发大纲.md) · [实验计划](experiments/README.md) · [测试范围](tests/README.md)

## 设计目标

首次校准用一个舒适亮度或区间初始化个人曲线。之后软件按用户偏好自动调光。用户手动接管时立即停止自动写入，待操作稳定后按需采样一次，局部更新个人曲线。支持 RGB 单摄与 RGB + IR 双摄。

程序写入、系统通知和用户反馈分别记录。来源无法确认时不学习。可选的活跃度统计仅用于评价，未纠正不等于满意。相机画面只在内存中处理，本地运行数据不进入版本库。

## 目录

| 路径 | 规划内容 |
|---|---|
| docs/ | 开发方案与设计决策 |
| src/auto_brightness/hardware/ | 摄像头、屏幕控制与状态监听 |
| src/auto_brightness/metering/ | 单摄与双摄图像特征 |
| src/auto_brightness/learning/ | 曲线、操作归因与在线学习 |
| src/auto_brightness/ui/ | 首次校准、托盘与设置 |
| experiments/ | 实验设计与离线回放 |
| tests/ | 合成事件与硬件验证 |
| packaging/ | Windows 构建配置 |

## 并行开发

[接口规范 v1](docs/接口规范.md) · [各分支启动提示词](docs/并行开发与启动提示词.md) · [Colab 笔记本](experiments/AutoBrightness_Colab.ipynb)
