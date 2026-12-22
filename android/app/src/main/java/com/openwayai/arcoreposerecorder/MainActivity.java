package com.openwayai.arcoreposerecorder;

import android.Manifest;
import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.net.Uri;
import android.opengl.GLSurfaceView;
import android.os.Bundle;
import android.os.Looper;
import android.util.Log;
import android.view.View;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

import com.google.ar.core.ArCoreApk;
import com.google.ar.core.exceptions.CameraNotAvailableException;
import com.google.ar.core.exceptions.UnavailableDeviceNotCompatibleException;
import com.google.ar.core.exceptions.UnavailableException;
import com.google.ar.core.exceptions.UnavailableUserDeclinedInstallationException;

import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;

/**
 * Minimal ARCore pose recorder UI.
 *
 * <p>Records to app-private storage and exports only through the Storage Access
 * Framework (ACTION_CREATE_DOCUMENT). No storage permission is requested and
 * nothing is uploaded.
 */
public class MainActivity extends Activity {

    private static final String TAG = "MainActivity";
    private static final int REQUEST_CAMERA_PERMISSION = 1001;
    private static final int REQUEST_EXPORT_JSONL = 1002;

    private TextView statusView;
    private Button startButton;
    private Button stopButton;
    private Button exportButton;
    private ArPoseRecorder recorder;

    private boolean permissionRequested;
    private boolean installRequested;
    private File exportSourceFile;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        int padding = dp(16);
        root.setPadding(padding, padding, padding, padding);

        statusView = new TextView(this);
        statusView.setTextSize(15);
        statusView.setText("初始化...");
        root.addView(statusView);

        startButton = new Button(this);
        startButton.setText("开始录制");
        root.addView(startButton);

        stopButton = new Button(this);
        stopButton.setText("停止录制");
        root.addView(stopButton);

        exportButton = new Button(this);
        exportButton.setText("导出 JSONL（SAF）");
        root.addView(exportButton);

        recorder = new ArPoseRecorder(this, new ArPoseRecorder.Listener() {
            @Override
            public void onStatus(String message) {
                if (!isFinishing() && !isDestroyed()) {
                    setStatus(message);
                }
            }

            @Override
            public void onError(String message) {
                if (!isFinishing() && !isDestroyed()) {
                    setStatus("错误: " + message);
                }
            }
        });

        // GL thread target for Session.update(); it is not a camera preview.
        GLSurfaceView glView = recorder.getView();
        glView.setBackgroundColor(Color.BLACK);
        int glSize = dp(64);
        root.addView(glView, new LinearLayout.LayoutParams(glSize, glSize));

        TextView glHint = new TextView(this);
        glHint.setTextSize(11);
        glHint.setText("GL 线程 OES 纹理区域（不渲染相机预览，不保存图像）");
        root.addView(glHint);

        setContentView(root);

        startButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                onStartClicked();
            }
        });
        stopButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                onStopClicked();
            }
        });
        exportButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                onExportClicked();
            }
        });
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (recorder != null) {
            recorder.setDisplayRotation(currentDisplayRotation());
        }
        tryResumeAr();
    }

    @Override
    protected void onPause() {
        super.onPause();
        if (recorder != null) {
            // GLSurfaceView pause first, then Session.pause(), then finalize log.
            recorder.pause();
        }
    }

    @Override
    protected void onDestroy() {
        super.onDestroy();
        if (recorder != null) {
            recorder.destroy();
            recorder = null;
        }
    }

    private void onStartClicked() {
        if (recorder.isSessionBlocked()) {
            // Recover from CameraNotAvailableException/update failure by pausing
            // and resuming the session before starting a new recording.
            recorder.pause();
        }
        if (!recorder.isSessionResumed()) {
            permissionRequested = false;
            installRequested = false;
            if (!tryResumeAr()) {
                return;
            }
        }
        recorder.startRecording();
    }

    private void onStopClicked() {
        if (recorder.isRecording()) {
            recorder.stopRecording();
        } else {
            setStatus("当前没有在录制。");
        }
    }

    private void onExportClicked() {
        if (recorder.isRecording()) {
            setStatus("录制进行中，请先点击“停止录制”再导出。");
            return;
        }
        File source = recorder.getLastCompletedFile();
        if (source == null || !source.isFile()) {
            setStatus("还没有可导出的日志文件，请先完成一次录制。");
            return;
        }

        Intent intent = new Intent(Intent.ACTION_CREATE_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.setType("application/x-ndjson");
        intent.putExtra(Intent.EXTRA_TITLE, source.getName());
        try {
            exportSourceFile = source;
            startActivityForResult(intent, REQUEST_EXPORT_JSONL);
            setStatus("请选择保存位置以创建 JSONL 文件...");
        } catch (ActivityNotFoundException e) {
            exportSourceFile = null;
            Log.e(TAG, "No document provider available for export", e);
            setStatus("未找到系统文件保存界面，无法导出。");
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != REQUEST_EXPORT_JSONL) {
            return;
        }
        File source = exportSourceFile;
        exportSourceFile = null;

        if (resultCode != RESULT_OK || data == null || data.getData() == null) {
            setStatus("导出已取消。");
            return;
        }
        if (source == null || !source.isFile()) {
            setStatus("导出失败：源日志文件不存在。");
            return;
        }

        Uri uri = data.getData();
        exportButton.setEnabled(false);
        setStatus("正在导出日志…");
        new Thread(() -> exportFile(source, uri), "PoseLogExport").start();
    }

    private void exportFile(File source, Uri destination) {
        String message;
        try (InputStream in = new FileInputStream(source);
                OutputStream out = getContentResolver().openOutputStream(destination, "w")) {
            if (out == null) {
                throw new IOException("Document provider did not open the file");
            }
            byte[] buffer = new byte[8192];
            int read;
            while ((read = in.read(buffer)) != -1) {
                out.write(buffer, 0, read);
            }
            message = "导出完成（" + source.getName() + "）";
        } catch (IOException | SecurityException e) {
            Log.e(TAG, "Export failed", e);
            message = "导出失败（" + describe(e) + "）";
        }
        String result = message;
        runOnUiThread(() -> {
            if (!isFinishing() && !isDestroyed()) {
                exportButton.setEnabled(true);
                setStatus(result);
            }
        });
    }

    private boolean tryResumeAr() {
        if (isFinishing() || isDestroyed()) {
            return false;
        }
        if (!hasCameraPermission()) {
            if (!permissionRequested) {
                permissionRequested = true;
                requestPermissions(new String[]{Manifest.permission.CAMERA},
                        REQUEST_CAMERA_PERMISSION);
                setStatus("需要相机权限才能运行 ARCore；请在系统提示中允许。");
            } else {
                setStatus("未授予相机权限，无法启动 ARCore；请在系统设置中允许相机权限。");
            }
            return false;
        }

        if (!ensureArCoreInstalled()) {
            return false;
        }
        if (recorder.isSessionResumed()) {
            return true;
        }

        try {
            recorder.resume();
            setStatus("ARCore 会话已启动；点击“开始录制”记录位姿。");
            return true;
        } catch (UnavailableException e) {
            Log.e(TAG, "ARCore session unavailable", e);
            setStatus("ARCore 不可用（" + describe(e) + "）");
        } catch (CameraNotAvailableException e) {
            Log.e(TAG, "Camera not available while resuming ARCore", e);
            setStatus("相机不可用，无法启动 ARCore 会话（" + describe(e) + "）");
        } catch (RuntimeException e) {
            Log.e(TAG, "Failed to start ARCore session", e);
            setStatus("启动 ARCore 会话失败（" + describe(e) + "）");
        }
        return false;
    }

    private boolean ensureArCoreInstalled() {
        try {
            ArCoreApk.InstallStatus status =
                    ArCoreApk.getInstance().requestInstall(this, !installRequested);
            if (status == ArCoreApk.InstallStatus.INSTALL_REQUESTED) {
                installRequested = true;
                setStatus("需要安装或更新 Google Play Services for AR；请在系统提示中完成安装后返回。");
                return false;
            }
            installRequested = false;
            return true;
        } catch (UnavailableDeviceNotCompatibleException e) {
            Log.e(TAG, "Device not compatible with ARCore", e);
            setStatus("此设备不支持 Google Play Services for AR（ARCore）。");
            return false;
        } catch (UnavailableUserDeclinedInstallationException e) {
            Log.e(TAG, "User declined ARCore installation", e);
            setStatus("已取消安装 Google Play Services for AR；点击“开始录制”可重试。");
            return false;
        } catch (RuntimeException e) {
            Log.e(TAG, "ARCore install check failed", e);
            setStatus("检查 Google Play Services for AR 失败（" + describe(e) + "）");
            return false;
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions,
                                           int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode != REQUEST_CAMERA_PERMISSION) {
            return;
        }
        if (grantResults.length > 0 && grantResults[0] == PackageManager.PERMISSION_GRANTED) {
            tryResumeAr();
        } else {
            setStatus("相机权限被拒绝，无法启动 ARCore 记录位姿。");
        }
    }

    private boolean hasCameraPermission() {
        return checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED;
    }

    private void setStatus(String message) {
        if (Looper.myLooper() == Looper.getMainLooper()) {
            statusView.setText(message);
        } else {
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    statusView.setText(message);
                }
            });
        }
    }

    @SuppressWarnings("deprecation")
    private int currentDisplayRotation() {
        return getWindowManager().getDefaultDisplay().getRotation();
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private static String describe(Throwable t) {
        String message = t.getMessage();
        return t.getClass().getSimpleName()
                + (message != null && !message.isEmpty() ? ": " + message : "");
    }
}
