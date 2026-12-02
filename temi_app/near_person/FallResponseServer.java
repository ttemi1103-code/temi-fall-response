package com.example.fallresponse; // 改成 App 的套件名稱

import android.os.Handler;
import android.os.Looper;
import android.util.Log;

import com.robotemi.sdk.Robot;
import com.robotemi.sdk.listeners.OnGoToLocationStatusChangedListener;
import com.robotemi.sdk.navigation.listener.OnCurrentPositionChangedListener;
import com.robotemi.sdk.navigation.model.Position;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/**
 * 讓電腦上的 Python 程式透過 Wi-Fi 派遣 Temi，並查詢是否已抵達。
 *
 * <pre>
 * GET  /locations  → {"locations": ["vr", "zone2", ...]}
 * POST /goto       {"location": "vr"} → {"request_id": "3", "location": "vr"}
 * GET  /status     → {"request_id": "3", "location": "vr", "status": "going", "description": "", "updated_ms": ...}
 * POST /stop       → {"ok": true}
 * GET  /position   → {"x": 1.2, "y": 3.4, "yaw": 0.5, "tilt": 0}（Temi 目前的地圖座標，公尺、弧度）
 * POST /goto_position {"x": 1.2, "y": 3.4, "yaw": 0.5} → {"request_id": "4", "location": "(1.20, 3.40)"}
 * </pre>
 *
 * status 直接使用 Temi SDK 的導航狀態：start、calculating、going、complete（已抵達）、abort（中止）、reposing，
 * 尚未收到 SDK 回報前為 requested，從未派遣時為 idle。
 *
 * 這是「派 Temi 到傷患旁」的版本，比 temi_app/FallResponseServer.java 多了 /position 和 /goto_position，
 * 用這個檔案取代原本的 FallResponseServer.java 即可，MainActivity.java 不用改。
 * 依座標派遣的導航狀態一樣由 OnGoToLocationStatusChangedListener 回報，需在實機確認。
 * 使用方式見 MainActivity.java：在 onRobotReady(true) 之後呼叫 start()，在 onDestroy() 呼叫 stop()。
 * AndroidManifest.xml 需要 &lt;uses-permission android:name="android.permission.INTERNET" /&gt;。
 */
public class FallResponseServer implements OnGoToLocationStatusChangedListener, OnCurrentPositionChangedListener {
    private static final String TAG = "FallResponseServer";
    public static final int DEFAULT_PORT = 8080;
    private static final int MAX_BODY_BYTES = 16 * 1024;
    private static final int SOCKET_TIMEOUT_MS = 5000;
    // 依座標派遣時，有些 SDK 版本不一定回報 complete，所以 Temi 停在目標這個距離（公尺）內也算抵達
    private static final double ARRIVE_RADIUS_M = 0.25;
    private static final long ARRIVE_MIN_MS = 1500; // 剛派遣時位置還沒更新，這段時間內不用距離判斷

    private final Robot robot;
    private final int port;
    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private ServerSocket serverSocket;
    private volatile boolean running;

    // 目前派遣的導航狀態，由 SDK 監聽器更新
    private int requestCounter = 0;
    private String requestId = "";
    private String targetLocation = "";
    private String status = "idle";
    private String description = "";
    private long updatedMs = System.currentTimeMillis();
    private boolean positionRequest = false; // 依座標派遣時，SDK 回報的地點名稱不固定，所以不比對名稱
    private Position currentPosition;
    private float targetX;
    private float targetY;
    private long requestedMs;

    public FallResponseServer(Robot robot) {
        this(robot, DEFAULT_PORT);
    }

    public FallResponseServer(Robot robot, int port) {
        this.robot = robot;
        this.port = port;
    }

    public synchronized void start() throws IOException {
        if (running) {
            return;
        }
        robot.addOnGoToLocationStatusChangedListener(this);
        robot.addOnCurrentPositionChangedListener(this);
        serverSocket = new ServerSocket(port);
        running = true;
        Thread acceptThread = new Thread(new Runnable() {
            @Override
            public void run() {
                acceptLoop();
            }
        }, "fall-response-server");
        acceptThread.setDaemon(true);
        acceptThread.start();
        Log.i(TAG, "已啟動，port " + port);
    }

    public synchronized void stop() {
        running = false;
        robot.removeOnGoToLocationStatusChangedListener(this);
        robot.removeOnCurrentPositionChangedListener(this);
        if (serverSocket != null) {
            try {
                serverSocket.close();
            } catch (IOException ignored) {
            }
        }
    }

    @Override
    public void onGoToLocationStatusChanged(String location, String newStatus, int descriptionId, String newDescription) {
        synchronized (this) {
            // 只記錄這次派遣的地點；Temi 會把地點名稱轉成小寫，所以比對時忽略大小寫
            if (!positionRequest && !location.equalsIgnoreCase(targetLocation)) {
                return;
            }
            status = newStatus;
            description = newDescription == null ? "" : newDescription;
            updatedMs = System.currentTimeMillis();
        }
        Log.i(TAG, "導航狀態：" + location + " → " + newStatus + " " + newDescription);
    }

    @Override
    public void onCurrentPositionChanged(Position position) {
        boolean arrivedByDistance = false;
        synchronized (this) {
            currentPosition = position;
            if (positionRequest && !status.equals("complete") && !status.equals("abort")
                    && System.currentTimeMillis() - requestedMs > ARRIVE_MIN_MS
                    && Math.hypot(position.getX() - targetX, position.getY() - targetY) <= ARRIVE_RADIUS_M) {
                status = "complete";
                description = "已到目標附近（依位置判斷）";
                updatedMs = System.currentTimeMillis();
                arrivedByDistance = true;
            }
        }
        if (arrivedByDistance) {
            Log.i(TAG, "依位置判斷已抵達 " + targetLocation);
        }
    }

    private void acceptLoop() {
        while (running) {
            try {
                final Socket socket = serverSocket.accept();
                new Thread(new Runnable() {
                    @Override
                    public void run() {
                        handle(socket);
                    }
                }).start();
            } catch (IOException e) {
                if (running) {
                    Log.w(TAG, "接收連線失敗", e);
                }
            }
        }
    }

    private void handle(Socket socket) {
        try {
            socket.setSoTimeout(SOCKET_TIMEOUT_MS);
            InputStream in = new BufferedInputStream(socket.getInputStream());
            String requestLine = readLine(in);
            if (requestLine == null) {
                return;
            }
            String[] parts = requestLine.split(" ");
            if (parts.length < 2) {
                respond(socket, 400, error("格式錯誤"));
                return;
            }
            String method = parts[0];
            String path = parts[1];
            int contentLength = 0;
            String header;
            while ((header = readLine(in)) != null && !header.isEmpty()) {
                int colon = header.indexOf(':');
                if (colon > 0 && header.substring(0, colon).trim().equalsIgnoreCase("Content-Length")) {
                    contentLength = Integer.parseInt(header.substring(colon + 1).trim());
                }
            }
            if (contentLength > MAX_BODY_BYTES) {
                respond(socket, 413, error("內容過大"));
                return;
            }
            String body = new String(readBytes(in, contentLength), StandardCharsets.UTF_8);
            route(socket, method, path, body);
        } catch (Exception e) {
            Log.w(TAG, "處理請求失敗", e);
            try {
                respond(socket, 500, error(String.valueOf(e.getMessage())));
            } catch (IOException ignored) {
            }
        } finally {
            try {
                socket.close();
            } catch (IOException ignored) {
            }
        }
    }

    private void route(Socket socket, String method, String path, String body) throws IOException, JSONException {
        if (method.equals("GET") && path.equals("/locations")) {
            JSONObject result = new JSONObject();
            result.put("locations", new JSONArray(locations()));
            respond(socket, 200, result);
        } else if (method.equals("GET") && path.equals("/status")) {
            respond(socket, 200, statusJson());
        } else if (method.equals("POST") && path.equals("/goto")) {
            goTo(socket, body);
        } else if (method.equals("GET") && path.equals("/position")) {
            sendPosition(socket);
        } else if (method.equals("POST") && path.equals("/goto_position")) {
            goToPosition(socket, body);
        } else if (method.equals("POST") && path.equals("/stop")) {
            mainHandler.post(new Runnable() {
                @Override
                public void run() {
                    robot.stopMovement();
                }
            });
            respond(socket, 200, new JSONObject().put("ok", true));
        } else {
            respond(socket, 404, error("沒有這個功能：" + method + " " + path));
        }
    }

    private void goTo(Socket socket, String body) throws IOException, JSONException {
        final String location = new JSONObject(body).optString("location", "").trim();
        List<String> available = locations();
        String matched = null;
        for (String name : available) {
            if (name.equalsIgnoreCase(location)) {
                matched = name;
            }
        }
        if (matched == null) {
            JSONObject result = error("Temi 上沒有地點：" + location);
            result.put("locations", new JSONArray(available));
            respond(socket, 404, result);
            return;
        }
        final String target = matched;
        JSONObject result;
        synchronized (this) {
            requestCounter += 1;
            requestId = String.valueOf(requestCounter);
            targetLocation = target;
            positionRequest = false;
            status = "requested";
            description = "";
            updatedMs = System.currentTimeMillis();
            result = new JSONObject().put("request_id", requestId).put("location", target);
        }
        // SDK 指令放在主執行緒執行
        mainHandler.post(new Runnable() {
            @Override
            public void run() {
                robot.goTo(target);
            }
        });
        Log.i(TAG, "派遣 Temi 前往 " + target);
        respond(socket, 200, result);
    }

    private void sendPosition(Socket socket) throws IOException, JSONException {
        Position position;
        synchronized (this) {
            position = currentPosition;
        }
        if (position == null) {
            respond(socket, 503, error("尚未收到 Temi 的位置，請讓 Temi 移動一下或確認地圖已載入"));
            return;
        }
        respond(socket, 200, new JSONObject()
                .put("x", position.getX())
                .put("y", position.getY())
                .put("yaw", position.getYaw())
                .put("tilt", position.getTiltAngle()));
    }

    private void goToPosition(Socket socket, String body) throws IOException, JSONException {
        JSONObject request = new JSONObject(body);
        if (!request.has("x") || !request.has("y")) {
            respond(socket, 400, error("需要 x、y（公尺），yaw（弧度）可省略"));
            return;
        }
        final float x = (float) request.getDouble("x");
        final float y = (float) request.getDouble("y");
        final float yaw = (float) request.optDouble("yaw", 0.0);
        JSONObject result;
        synchronized (this) {
            requestCounter += 1;
            requestId = String.valueOf(requestCounter);
            targetLocation = String.format(Locale.US, "(%.2f, %.2f)", x, y);
            positionRequest = true;
            targetX = x;
            targetY = y;
            requestedMs = System.currentTimeMillis();
            status = "requested";
            description = "";
            updatedMs = requestedMs;
            result = new JSONObject().put("request_id", requestId).put("location", targetLocation);
        }
        mainHandler.post(new Runnable() {
            @Override
            public void run() {
                robot.goToPosition(new Position(x, y, yaw, 0));
            }
        });
        Log.i(TAG, "派遣 Temi 前往座標 " + result.optString("location") + " yaw=" + yaw);
        respond(socket, 200, result);
    }

    private List<String> locations() {
        List<String> result = robot.getLocations();
        return result == null ? new ArrayList<String>() : result;
    }

    private synchronized JSONObject statusJson() throws JSONException {
        return new JSONObject()
                .put("request_id", requestId)
                .put("location", targetLocation)
                .put("status", status)
                .put("description", description)
                .put("updated_ms", updatedMs);
    }

    private static JSONObject error(String message) {
        try {
            return new JSONObject().put("error", message);
        } catch (JSONException e) {
            return new JSONObject();
        }
    }

    private static void respond(Socket socket, int code, JSONObject body) throws IOException {
        byte[] bytes = body.toString().getBytes(StandardCharsets.UTF_8);
        String head = String.format(Locale.US,
                "HTTP/1.1 %d %s\r\nContent-Type: application/json; charset=utf-8\r\nContent-Length: %d\r\nConnection: close\r\n\r\n",
                code, code == 200 ? "OK" : "Error", bytes.length);
        OutputStream out = socket.getOutputStream();
        out.write(head.getBytes(StandardCharsets.US_ASCII));
        out.write(bytes);
        out.flush();
    }

    private static String readLine(InputStream in) throws IOException {
        ByteArrayOutputStream line = new ByteArrayOutputStream();
        int b;
        while ((b = in.read()) != -1) {
            if (b == '\n') {
                break;
            }
            if (b != '\r') {
                line.write(b);
            }
        }
        if (b == -1 && line.size() == 0) {
            return null;
        }
        return new String(line.toByteArray(), StandardCharsets.UTF_8);
    }

    private static byte[] readBytes(InputStream in, int length) throws IOException {
        byte[] data = new byte[length];
        int read = 0;
        while (read < length) {
            int n = in.read(data, read, length - read);
            if (n == -1) {
                throw new IOException("內容不完整");
            }
            read += n;
        }
        return data;
    }
}
