# OpenWayAI

OpenWayAI 是一个室内导航项目，探索如何用普通手机把访客从建筑入口引导到正确的门，以及如何让场地方低成本维护地图。

**当前开发：岗位 A 位姿基线。** 先验手机如何记录方向和位置、电脑如何回放，以及跟踪中断时如何表示无效。试点场地和导航技术路线仍未定；这不是一套已跑通的导航系统。

- [项目基线](PROJECT.md)：做什么、先验证什么、还有什么不确定。
- [岗位 A](ROLE-A.md)：定位与感知的职责，以及对 B、C 的接口。
- [位姿日志](POSE-LOG.md)：字段口径、验证与回放命令。
- [真机验收](FIELD-CHECK.md)：APK 构建和现场检查步骤。
- [协作约定](COLLABORATION.md)：证据、验收、资料与跨会话接续。

不接手机也可以用 Python 3.10+ 重跑合成样例，不需安装 Python 第三方包：

```sh
python -m unittest discover -s tests -v
python pose_replay.py summarize fixtures/pose-synthetic.jsonl
```
