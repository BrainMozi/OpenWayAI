# 岗位 A｜第一轮真机验收

这次只验证**真机能记录，文件能导出，电脑能读，追踪不可用时不会留下假位姿**。不验导航成功率或绝对定位精度。

## 准备

- 一台 [ARCore 兼容](https://developers.google.com/ar/devices)的 Android 手机，装有 Google Play Services for AR。仅在授权、走动安全的区域测试。
- 安装本阶段的调试 APK。可从 GitHub Actions 的 `openway-pose-debug` 工件解压，或用 JDK 17、Gradle 8.9、Android SDK Platform 35 和 Build Tools 34.0.0，在 `android/` 执行 `gradle assembleDebug`。安装失败也记录机型、系统和界面提示，不以模拟代替真机。

## 操作和通过条件

1. 启动应用并允许相机权限。界面只显示跟踪状态，不预览或保存相机画面。开始录制，在有纹理的区域缓慢直走一小段，再原地停下。停止后，在退出应用前导出 JSONL。
2. 第二次短录：先正常追踪，短暂遮住相机后恢复。不要边遮挡边走。设备不一定会报告状态变化；如没看到，写“未观察到追踪中断”，不要凭动作猜测。
3. 导出时选择手机本地目录，不选网盘。将两个文件复制到项目的 `local-data/`，分别验证、汇总、回放。例如：

```sh
python pose_replay.py validate local-data/straight.jsonl
python pose_replay.py summarize local-data/straight.jsonl
python pose_replay.py replay local-data/straight.jsonl
```

- **采集链通过**：文件可导出、有 `source: arcore` 和至少一条 `TRACKING`，时间严格递增；电脑能读完并回放。不以距离看似合理代替精度检查。
- **断追链通过**：真机日志出现 `PAUSED` / `STOPPED` 时，位置和四元数为 `null`。如果真机未出现该状态，保留证据并标为未验；合成测试单独有效。
- 保留设备型号、Android 版本、构建提交、路线条件、结果、失败提示和原文件名即可。实地日志不提交。无授权时不做场地采集，不把模拟记录改标为实测。

通过后再请 B 提供一个有原点、轴向和独立检查点的场地基准；C 已可用公开合成文件验证消费与失效处理。
