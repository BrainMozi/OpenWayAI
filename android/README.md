# Android 位姿记录器

OpenWay 的调试采集器：显式开始和停止，记录约 10 Hz 的 ARCore 位姿；优先保留跟踪状态切换。仅记录数值，不显示或保存相机画面，不主动上传。导出后续操作见[真机验收](../FIELD-CHECK.md)，字段约定见[位姿日志](../POSE-LOG.md)。

## 构建

使用 JDK 17、Gradle 8.9、Android SDK Platform 35 和 Build Tools 34.0.0。设置 `ANDROID_HOME` 或本地 `android/local.properties` 的 `sdk.dir`，在本目录运行：

```sh
gradle --no-daemon assembleDebug lintDebug
```

APK 写入 `app/build/outputs/apk/debug/app-debug.apk`。仓库不内置 Gradle 二进制、Android SDK 或设备数据；GitHub Actions 也会执行同一个构建。AGP 固定为 8.7.3，ARCore SDK 为 1.48.0。手机须满足 ARCore 支持条件，项目最低 Android API 是 24。
