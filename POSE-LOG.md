# 位姿日志 v0.1

这是岗位 A 给 B/C 的**会话坐标日志**，不是建筑地图位置。真机导出和合成样例用同一格式。每个 UTF-8 JSONL 文件只含一次采集，同一文件内 `session_id`、`source` 不变。

| 字段 | 含义 |
| --- | --- |
| `schema_version` | 固定字符串 `"0.1"`。 |
| `session_id` | 非空采集标识。打开新采集时生成，不用于识别设备或个人。 |
| `source` | `arcore` 或 `synthetic`。合成记录不算实地证据。 |
| `frame` | 固定 `arcore_session`。原点和朝向来自 ARCore，不同采集不能直接拼接。 |
| `t_ns` | 非负 64 位有符号整数纳秒，同一文件严格递增。Android 导出从首个录入帧起计，不是 Unix 时间，也不用于跨设备对时。 |
| `tracking` | `TRACKING`、`PAUSED` 或 `STOPPED`。它是跟踪状态，不代表绝对定位精度。 |
| `position_m` | 跟踪中为三个处于 Android `float` 范围内的有限数 `[x,y,z]`，单位米；其余状态为 `null`。 |
| `orientation_xyzw` | 跟踪中为单位四元数 `[x,y,z,w]`（模长允许偏差 `0.001`）；其余状态为 `null`。 |

位姿是物理相机相对 ARCore 世界坐标的刚体变换，不是手机屏幕方向。ARCore 使用右手坐标系，相机朝局部 `-Z`，竖直向上为 `+Y`；不能把 `x,y` 直接当作楼层平面。ARCore 更新对环境的估计时也可能修正世界坐标中的位姿，因此即使一直 `TRACKING`，原始轨迹也只用于诊断。本版没有 `floor_id`、`map_version` 或建筑变换字段；B 要叠到地图上，须先提供可复测参考点并定义转换。C 可以消费两类记录并验证失效处理，但不得用这个版本直接发导航指令。

## 复核入口

```sh
python pose_replay.py validate fixtures/pose-synthetic.jsonl
python pose_replay.py summarize fixtures/pose-synthetic.jsonl
python pose_replay.py replay fixtures/pose-synthetic.jsonl
```

回放按原始顺序输出，不模拟实际发送速率；需要实时节奏的消费者按相邻 `t_ns` 差另行调度。统计只累计相邻有效样本的距离，不跨断追区间，不等于真实行走距离。有效采集也可能因系统无法提供新帧而中断；不能用最近的 `TRACKING` 状态无限续用。

来源：[ARCore Pose](https://developers.google.com/ar/reference/java/com/google/ar/core/Pose)、[Camera](https://developers.google.com/ar/reference/java/com/google/ar/core/Camera)、[Frame](https://developers.google.com/ar/reference/java/com/google/ar/core/Frame)。
