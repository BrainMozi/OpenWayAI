# OpenWayAI ARCore 位姿记录器（Android）

`android/` 下的独立 Gradle 工程：AGP 8.7.3、Gradle 8.9、JDK 17，`compileSdk 35`、`minSdk 24`、`targetSdk 34`，依赖 `com.google.ar:core:1.48.0`。Gradle wrapper 由主代理补齐；本目录不包含根仓库文件修改。

## 构建

需要本机提供 JDK 17、Android SDK Platform 35 和 `android/local.properties`（`sdk.dir=...`），然后：

```powershell
cd android
.\gradlew.bat :app:assembleDebug
```

## 应用行为

- 一个 `MainActivity`：显式“开始录制 / 停止录制 / 导出 JSONL（SAF）”，状态栏显示权限、ARCore 安装、会话、录制和错误信息。
- `ArPoseRecorder` 持有 `GLSurfaceView` 和 GL 线程；在 GL 线程创建并绑定 `GLES11Ext.GL_TEXTURE_EXTERNAL_OES` 纹理后调用 `Session.update()`。不采样/渲染相机预览，不读取或保存任何图像。
- 生命周期顺序：`onResume` 中先 `Session.resume()` 再 `GLSurfaceView.onResume()`；`onPause` 中先 `GLSurfaceView.onPause()` 再 `Session.pause()`，并关闭当前 JSONL 写入器。
- 运行权限仅请求 `CAMERA`；通过 `ArCoreApk.requestInstall()` 处理 Google Play Services for AR 的安装/更新提示及不可用、拒绝安装等异常。
- 帧时间戳只用 `Frame.getTimestamp()` 做去重/单调过滤（忽略 0、重复、倒退），不作为 Unix 时间；`t_ns` 是相对本次录制首条记录的纳秒数。
- 常规采样约 10 Hz（100 ms）；跟踪状态切换时优先记录当前帧，每个实际 frame 最多一条。非 `TRACKING` 帧不读取相机位姿，但仍记录 `PAUSED`/`STOPPED` 以保留 tracking loss。
- 录制文件落在 app-private：`getFilesDir()/pose_logs/pose-<session_id>.jsonl`。导出只通过 `ACTION_CREATE_DOCUMENT` 让用户选择保存位置后复制，不申请存储权限、不联网上传。

## JSONL 合同（schema_version 0.1）

每行一个 UTF-8 JSON 对象：

```json
{"schema_version":"0.1","session_id":"<uuid>","source":"arcore","frame":"arcore_session","t_ns":0,"tracking":"PAUSED","position_m":null,"orientation_xyzw":null}
```

- `t_ns`：非负、从本次录制首条记录起严格递增（纳秒）。
- `tracking`：`TRACKING` | `PAUSED` | `STOPPED`。
- `position_m`：`[x,y,z]`；`orientation_xyzw`：`[x,y,z,w]`（ARCore 四元数顺序）。
- 非 `TRACKING` 时两个位姿字段显式写为 `null`（使用 `JSONObject.NULL` 保留 key）。

## 验证状态

当前开发机未找到 JDK、Gradle、Android SDK 或已有 ARCore 依赖缓存，因此未执行 Gradle 构建、APK 安装和真机运行；已完成源码静态复核。真机验证需要主代理补齐工具链后进行。
