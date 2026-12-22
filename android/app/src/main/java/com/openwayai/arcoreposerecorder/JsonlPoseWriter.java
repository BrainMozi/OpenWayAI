package com.openwayai.arcoreposerecorder;

import java.io.BufferedOutputStream;
import java.io.Closeable;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/**
 * Writes one UTF-8 JSON object per line.
 *
 * <p>Contract (schema_version 0.1):
 * schema_version, session_id, source, frame, t_ns, tracking,
 * position_m, orientation_xyzw. For non-TRACKING records both pose fields are
 * explicitly JSON null (JSONObject.NULL), not omitted.
 */
final class JsonlPoseWriter implements Closeable {

    static final String SCHEMA_VERSION = "0.1";
    static final String SOURCE = "arcore";
    static final String FRAME = "arcore_session";

    private final OutputStream out;
    private final String sessionId;
    private boolean closed;
    private int recordCount;
    private long lastTNs = -1L;

    JsonlPoseWriter(File file, String sessionId) throws IOException {
        if (file == null) {
            throw new IllegalArgumentException("file must not be null");
        }
        if (sessionId == null || sessionId.isEmpty()) {
            throw new IllegalArgumentException("session_id must not be empty");
        }
        this.sessionId = sessionId;
        this.out = new BufferedOutputStream(new FileOutputStream(file, false));
    }

    /**
     * @param tNs session-relative timestamp in nanoseconds, non-negative and strictly increasing
     * @param tracking "TRACKING", "PAUSED" or "STOPPED"
     * @param position [x, y, z] when TRACKING, otherwise null
     * @param orientation [x, y, z, w] when TRACKING, otherwise null
     */
    synchronized void write(long tNs, String tracking, float[] position, float[] orientation)
            throws IOException {
        if (closed) {
            throw new IOException("Writer is closed");
        }
        if (tNs < 0) {
            throw new IOException("t_ns must be non-negative: " + tNs);
        }
        if (tNs <= lastTNs) {
            throw new IOException("t_ns must be strictly increasing: " + tNs + " <= " + lastTNs);
        }
        if (!"TRACKING".equals(tracking) && !"PAUSED".equals(tracking) && !"STOPPED".equals(tracking)) {
            throw new IOException("Unexpected tracking value: " + tracking);
        }
        boolean isTracking = "TRACKING".equals(tracking);
        if (isTracking) {
            if (position == null || position.length != 3) {
                throw new IOException("TRACKING record requires position_m[3]");
            }
            if (orientation == null || orientation.length != 4) {
                throw new IOException("TRACKING record requires orientation_xyzw[4]");
            }
        } else if (position != null || orientation != null) {
            throw new IOException("Non-TRACKING record must not carry a pose");
        }

        try {
            JSONObject record = new JSONObject();
            record.put("schema_version", SCHEMA_VERSION);
            record.put("session_id", sessionId);
            record.put("source", SOURCE);
            record.put("frame", FRAME);
            record.put("t_ns", tNs);
            record.put("tracking", tracking);

            if (isTracking) {
                JSONArray pos = new JSONArray();
                pos.put((double) position[0]);
                pos.put((double) position[1]);
                pos.put((double) position[2]);
                record.put("position_m", pos);

                JSONArray quat = new JSONArray();
                quat.put((double) orientation[0]);
                quat.put((double) orientation[1]);
                quat.put((double) orientation[2]);
                quat.put((double) orientation[3]);
                record.put("orientation_xyzw", quat);
            } else {
                // JSONObject.NULL keeps the keys present as explicit JSON null values.
                record.put("position_m", JSONObject.NULL);
                record.put("orientation_xyzw", JSONObject.NULL);
            }

            out.write(record.toString().getBytes(StandardCharsets.UTF_8));
            out.write('\n');
            lastTNs = tNs;
            recordCount++;
        } catch (JSONException e) {
            throw new IOException("Failed to encode pose record", e);
        }
    }

    synchronized int getRecordCount() {
        return recordCount;
    }

    @Override
    public synchronized void close() throws IOException {
        if (closed) {
            return;
        }
        closed = true;
        try {
            out.flush();
        } finally {
            out.close();
        }
    }
}
