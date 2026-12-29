# Auto Brightness Change

面向 Windows 笔记本内屏的自动亮度调节原型。目前可运行模拟学习、只读亮度监听与单档背光测试。真实设备持续自动调光尚未启用。

[阅读开发大纲](docs/开发大纲.md) · [实验计划](experiments/README.md) · [测试范围](tests/README.md)

## 快速运行

在项目根目录打开 PowerShell，使用 Python 3.12。以下命令不会打开摄像头或修改亮度。

```powershell
$env:PYTHONPATH='src'
python -m auto_brightness demo
python -m auto_brightness status
python -m auto_brightness watch --count 3
```

demo 使用内存数据库和模拟屏幕。watch 省略 --count 时持续运行，用 Ctrl+C 停止，只有变化和稳定事件会输出。缺少独立证据的亮度变化归为 UNKNOWN，不进入训练。

显式执行 `python -m auto_brightness test-panel` 会在唯一活动内屏尝试改变一个百分点，并在回读仍为测试档位时恢复。检测到外部变化时放弃恢复。驱动异常、进程中止或两次检查之间的竞争都可能影响恢复，请核对 final。测试和实际持续调光分开。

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
