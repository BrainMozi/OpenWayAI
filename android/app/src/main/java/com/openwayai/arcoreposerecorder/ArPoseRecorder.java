package com.openwayai.arcoreposerecorder;

import android.app.Activity;
import android.opengl.GLES11Ext;
import android.opengl.GLES20;
import android.opengl.GLSurfaceView;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;
import android.view.Surface;

import com.google.ar.core.Camera;
import com.google.ar.core.Config;
import com.google.ar.core.Frame;
import com.google.ar.core.Pose;
import com.google.ar.core.Session;
import com.google.ar.core.TrackingState;
import com.google.ar.core.exceptions.CameraNotAvailableException;
import com.google.ar.core.exceptions.UnavailableException;

import java.io.File;
import java.io.IOException;
import java.util.UUID;

import javax.microedition.khronos.egl.EGLConfig;
import javax.microedition.khronos.opengles.GL10;

/**
 * Owns the ARCore session, the GLSurfaceView/GL thread, and the pose log writer.
 *
 * <p>The GL thread creates an external OES texture and calls Session.update().
 * No camera preview is rendered and no image is saved. Poses are only read when
 * Camera.getTrackingState() is TRACKING; non-TRACKING frames are still recorded
 * with explicit null pose fields so tracking loss stays visible.
 */
final class ArPoseRecorder implements GLSurfaceView.Renderer {

    interface Listener {
        void onStatus(String message);

        void onError(String message);
    }

    private static final String TAG = "ArPoseRecorder";
    private static final long SAMPLE_INTERVAL_NS = 100_000_000L; // ~10 Hz
    private static final long STATUS_INTERVAL_NS = 1_000_000_000L;

    private final Activity activity;
    private final GLSurfaceView glView;
    private final Listener listener;
    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private final Object lock = new Object();

    private volatile Session session;
    private volatile boolean sessionResumed;
    private volatile boolean sessionUpdateEnabled;
    private volatile boolean sessionUpdateBlocked;
    private volatile boolean surfaceResumed;
    private volatile int displayRotation = Surface.ROTATION_0;
    // Only the GL thread owns these context-specific handles.
    private int textureId;
    private Session textureSession;
    private int surfaceWidth = 1;
    private int surfaceHeight = 1;
    private int appliedRotation = -1;

    // Guarded by lock.
    private JsonlPoseWriter writer;
    private File currentFile;
    private File lastCompletedFile;
    private int lastCompletedRecordCount;
    private boolean recording;
    private int recordCount;
    private long anchorNs = -1L;
    private long lastFrameTimestampNs;
    private long lastRecordedTNs = -1L;
    private String lastRecordedTracking;
    private long lastStatusTNs = -1L;

    ArPoseRecorder(Activity activity, Listener listener) {
        this.activity = activity;
        this.listener = listener;
        this.glView = new GLSurfaceView(activity);
        this.glView.setEGLContextClientVersion(2);
        this.glView.setPreserveEGLContextOnPause(true);
        this.glView.setRenderer(this);
        this.glView.setRenderMode(GLSurfaceView.RENDERMODE_CONTINUOUSLY);
    }

    GLSurfaceView getView() {
        return glView;
    }

    void setDisplayRotation(int rotation) {
        displayRotation = rotation;
    }

    boolean isSessionResumed() {
        return sessionResumed;
    }

    boolean isSessionBlocked() {
        return sessionUpdateBlocked;
    }

    boolean isRecording() {
        synchronized (lock) {
            return recording;
        }
    }

    File getLastCompletedFile() {
        synchronized (lock) {
            return lastCompletedFile;
        }
    }

    int getLastCompletedRecordCount() {
        synchronized (lock) {
            return lastCompletedRecordCount;
        }
    }

    /**
     * Resumes the ARCore session first, then the GLSurfaceView. Must be called
     * only after camera permission is granted and ARCore is installed.
     */
    void resume() throws UnavailableException, CameraNotAvailableException {
        if (sessionResumed) {
            if (!surfaceResumed) {
                sessionUpdateEnabled = true;
                glView.onResume();
                surfaceResumed = true;
            }
            return;
        }

        if (session == null) {
            Session newSession = new Session(activity);
            try {
                Config config = new Config(newSession);
                config.setUpdateMode(Config.UpdateMode.LATEST_CAMERA_IMAGE);
                newSession.configure(config);
            } catch (RuntimeException e) {
                try {
                    newSession.close();
                } catch (RuntimeException closeError) {
                    Log.e(TAG, "Failed to close session after configure failure", closeError);
                }
                throw e;
            }
            session = newSession;
        }

        sessionUpdateBlocked = false;
        try {
            session.resume();
        } catch (CameraNotAvailableException e) {
            // Discard the session so the next attempt starts from a clean state.
            Session failed = session;
            session = null;
            closeSessionAsync(failed);
            throw e;
        }
        sessionResumed = true;
        sessionUpdateEnabled = true;
        glView.onResume();
        surfaceResumed = true;
    }

    /**
     * Pauses the GLSurfaceView first, then the ARCore session, then finalizes
     * any recording so the JSONL writer is flushed and closed.
     */
    void pause() {
        sessionUpdateEnabled = false;

        if (surfaceResumed) {
            glView.onPause();
            surfaceResumed = false;
        }

        Session s = session;
        Session failedSession = null;
        if (s != null && sessionResumed) {
            synchronized (lock) {
                try {
                    s.pause();
                } catch (RuntimeException e) {
                    Log.e(TAG, "Failed to pause ARCore session", e);
                    postError("暂停 ARCore 会话失败: " + describe(e));
                    failedSession = s;
                    session = null;
                } finally {
                    sessionResumed = false;
                }
            }
        }
        closeSessionAsync(failedSession);

        stopRecordingInternal("应用暂停");
    }

    void startRecording() {
        if (!sessionResumed || sessionUpdateBlocked) {
            postError("ARCore 会话未运行，无法开始录制");
            return;
        }

        File file = null;
        IOException createError = null;
        boolean alreadyRecording = false;

        synchronized (lock) {
            if (recording) {
                alreadyRecording = true;
            } else {
                String sessionId = UUID.randomUUID().toString();
                File dir = new File(activity.getFilesDir(), "pose_logs");
                if (!dir.exists() && !dir.mkdirs()) {
                    createError = new IOException("Cannot create directory: " + dir.getAbsolutePath());
                } else {
                    File candidate = new File(dir, "pose-" + sessionId + ".jsonl");
                    try {
                        writer = new JsonlPoseWriter(candidate, sessionId);
                        currentFile = candidate;
                        file = candidate;
                        recordCount = 0;
                        anchorNs = -1L;
                        lastFrameTimestampNs = 0L;
                        lastRecordedTNs = -1L;
                        lastRecordedTracking = null;
                        lastStatusTNs = -1L;
                        recording = true;
                    } catch (IOException e) {
                        createError = e;
                        writer = null;
                        currentFile = null;
                    }
                }
            }
        }

        if (alreadyRecording) {
            postStatus("已经在录制中");
            return;
        }
        if (createError != null) {
            Log.e(TAG, "Failed to create pose log", createError);
            postError("创建位姿日志失败: " + describe(createError));
            return;
        }
        postStatus("录制已开始，文件: " + pathOf(file));
    }

    void stopRecording() {
        stopRecordingInternal("用户停止");
    }

    private void stopRecordingInternal(String reason) {
        File file;
        int count;
        IOException closeError;

        synchronized (lock) {
            if (!recording) {
                return;
            }
            file = currentFile;
            count = recordCount;
            closeError = closeWriterLocked();
        }

        if (closeError != null) {
            Log.e(TAG, "Failed to close pose log", closeError);
            postError("关闭位姿日志失败: " + describe(closeError)
                    + "；已记录 " + count + " 条，文件: " + pathOf(file));
            return;
        }
        postStatus("录制已停止（" + reason + "），记录 " + count + " 条，文件: " + pathOf(file));
    }

    /** Caller must hold lock. */
    private IOException closeWriterLocked() {
        IOException closeError = null;
        if (writer != null) {
            try {
                writer.close();
            } catch (IOException e) {
                closeError = e;
            } finally {
                writer = null;
            }
        }
        if (currentFile != null) {
            lastCompletedFile = currentFile;
            lastCompletedRecordCount = recordCount;
        }
        currentFile = null;
        recording = false;
        return closeError;
    }

    void destroy() {
        pause();
        mainHandler.removeCallbacksAndMessages(null);

        Session s = session;
        session = null;
        closeSessionAsync(s);
    }

    private void closeSessionAsync(final Session s) {
        if (s == null) {
            return;
        }
        Thread closer = new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    s.close();
                } catch (RuntimeException e) {
                    Log.e(TAG, "Failed to close ARCore session", e);
                }
            }
        }, "ArSessionClose");
        closer.setDaemon(true);
        closer.start();
    }

    @Override
    public void onSurfaceCreated(GL10 gl, EGLConfig config) {
        textureId = 0;
        textureSession = null;
        appliedRotation = -1;
        int[] textures = new int[1];
        GLES20.glGenTextures(1, textures, 0);
        int glError = GLES20.glGetError();
        if (glError != GLES20.GL_NO_ERROR || textures[0] == 0) {
            Log.e(TAG, "Failed to create OES texture, glError=0x" + Integer.toHexString(glError));
            postError("创建 GLES 外部 OES 纹理失败（glError=0x" + Integer.toHexString(glError) + "）");
            return;
        }

        textureId = textures[0];
        GLES20.glBindTexture(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, textureId);
        GLES20.glTexParameteri(GLES11Ext.GL_TEXTURE_EXTERNAL_OES,
                GLES20.GL_TEXTURE_MIN_FILTER, GLES20.GL_LINEAR);
        GLES20.glTexParameteri(GLES11Ext.GL_TEXTURE_EXTERNAL_OES,
                GLES20.GL_TEXTURE_MAG_FILTER, GLES20.GL_LINEAR);
        GLES20.glTexParameteri(GLES11Ext.GL_TEXTURE_EXTERNAL_OES,
                GLES20.GL_TEXTURE_WRAP_S, GLES20.GL_CLAMP_TO_EDGE);
        GLES20.glTexParameteri(GLES11Ext.GL_TEXTURE_EXTERNAL_OES,
                GLES20.GL_TEXTURE_WRAP_T, GLES20.GL_CLAMP_TO_EDGE);
        GLES20.glBindTexture(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, 0);
    }

    @Override
    public void onSurfaceChanged(GL10 gl, int width, int height) {
        surfaceWidth = Math.max(1, width);
        surfaceHeight = Math.max(1, height);
        appliedRotation = -1;
    }

    @Override
    public void onDrawFrame(GL10 gl) {
        // No camera preview is rendered and no image is saved. Clearing keeps
        // the GL surface valid for the ARCore update call.
        GLES20.glClearColor(0f, 0f, 0f, 1f);
        GLES20.glClear(GLES20.GL_COLOR_BUFFER_BIT);

        Session s = session;
        if (s == null) {
            return;
        }

        synchronized (lock) {
            if (!sessionResumed || !sessionUpdateEnabled || sessionUpdateBlocked) {
                return;
            }

            Frame frame;
            try {
                if (textureId == 0) {
                    throw new IllegalStateException("OpenGL camera texture unavailable");
                }
                // The GL surface can appear before camera permissions or the ARCore session.
                if (textureSession != s) {
                    s.setCameraTextureName(textureId);
                    textureSession = s;
                    appliedRotation = -1;
                }
                int rotation = displayRotation;
                if (appliedRotation != rotation) {
                    s.setDisplayGeometry(rotation, surfaceWidth, surfaceHeight);
                    appliedRotation = rotation;
                }
                frame = s.update();
            } catch (CameraNotAvailableException e) {
                sessionUpdateBlocked = true;
                sessionUpdateEnabled = false;
                Log.e(TAG, "ARCore camera not available during update", e);
                stopRecordingInternal("相机不可用");
                postError("ARCore 相机不可用（CameraNotAvailableException）: " + describe(e));
                return;
            } catch (RuntimeException e) {
                sessionUpdateBlocked = true;
                sessionUpdateEnabled = false;
                Log.e(TAG, "ARCore Session.update() failed", e);
                stopRecordingInternal("ARCore 更新失败");
                postError("ARCore 更新失败（" + e.getClass().getSimpleName() + "）: " + describe(e));
                return;
            }

            if (frame == null) {
                return;
            }
            processFrameLocked(frame);
        }
    }

    /** Caller must hold lock. */
    private void processFrameLocked(Frame frame) {
        long timestampNs = frame.getTimestamp();
        // ARCore returns 0 while the camera is starting up; repeated updates may
        // return the same frame timestamp. Ignore zero, duplicate and backward
        // timestamps before they can affect sampling or session-relative time.
        if (timestampNs <= 0) {
            return;
        }
        if (!recording || writer == null) {
            return;
        }
        if (timestampNs <= lastFrameTimestampNs) {
            return;
        }
        lastFrameTimestampNs = timestampNs;

        Camera camera = frame.getCamera();
        TrackingState state = camera.getTrackingState();
        String tracking = mapTrackingState(state);

        // The first accepted frame anchors session-relative time at t_ns = 0.
        if (anchorNs < 0) {
            anchorNs = timestampNs;
        }
        long tNs = timestampNs - anchorNs;

        boolean trackingChanged = !tracking.equals(lastRecordedTracking);
        boolean sampleDue = lastRecordedTNs < 0
                || (tNs - lastRecordedTNs >= SAMPLE_INTERVAL_NS);
        // Tracking transitions win over the regular sampling interval, but
        // this is still at most one record per actual frame.
        if (!trackingChanged && !sampleDue) {
            return;
        }

        String statusMessage = null;
        String errorMessage = null;

        try {
            float[] position = null;
            float[] orientation = null;
            if (state == TrackingState.TRACKING) {
                Pose pose = camera.getPose();
                position = pose.getTranslation();
                orientation = pose.getRotationQuaternion();
            }
            // For PAUSED/STOPPED, pose is never read and writer emits explicit nulls.
            writer.write(tNs, tracking, position, orientation);
            recordCount++;
            lastRecordedTNs = tNs;
            lastRecordedTracking = tracking;

            if (trackingChanged || lastStatusTNs < 0
                    || (tNs - lastStatusTNs >= STATUS_INTERVAL_NS)) {
                lastStatusTNs = tNs;
                statusMessage = "录制中: " + tracking + "，记录 " + recordCount + " 条";
            }
        } catch (IOException | RuntimeException e) {
            Log.e(TAG, "Failed to record pose", e);
            errorMessage = "写入位姿日志失败: " + describe(e);
            File stoppedFile = currentFile;
            int stoppedCount = recordCount;
            IOException closeError = closeWriterLocked();
            if (closeError != null) {
                Log.e(TAG, "Failed to close pose log after write failure", closeError);
                errorMessage += "；关闭日志也失败: " + describe(closeError);
            }
            errorMessage += "；录制已停止，已记录 " + stoppedCount + " 条，文件: "
                    + pathOf(stoppedFile);
        }

        if (statusMessage != null) {
            postStatus(statusMessage);
        }
        if (errorMessage != null) {
            postError(errorMessage);
        }
    }

    private static String mapTrackingState(TrackingState state) {
        if (state == TrackingState.TRACKING) {
            return "TRACKING";
        }
        if (state == TrackingState.PAUSED) {
            return "PAUSED";
        }
        return "STOPPED";
    }

    private void postStatus(String message) {
        mainHandler.post(new Runnable() {
            @Override
            public void run() {
                listener.onStatus(message);
            }
        });
    }

    private void postError(String message) {
        Log.e(TAG, message);
        mainHandler.post(new Runnable() {
            @Override
            public void run() {
                listener.onError(message);
            }
        });
    }

    private static String pathOf(File file) {
        return file != null ? file.getAbsolutePath() : "无";
    }

    private static String describe(Throwable t) {
        String message = t.getMessage();
        return t.getClass().getSimpleName() + (message != null && !message.isEmpty() ? ": " + message : "");
    }
}
