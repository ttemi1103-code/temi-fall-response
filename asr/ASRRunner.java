import java.io.BufferedReader;
import java.io.File;
import java.io.IOException;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;

public class ASRRunner {

    private static final String RESULT_PREFIX = "ASR_RESULT:";

    public static void main(String[] args) {
        try {
            String result = runAsr();
            System.out.println("最終辨識結果：" + (result != null ? result : "（無結果）"));
        } catch (Exception e) {
            e.printStackTrace();
        }
    }

    public static String runAsr() throws IOException, InterruptedException {
        String projectPath = System.getProperty("user.home") + File.separator + "asr-project";

        boolean isWindows = System.getProperty("os.name").toLowerCase().contains("win");
        File python = isWindows
                ? new File(projectPath, ".venv\\Scripts\\python.exe")
                : new File(projectPath, ".venv/bin/python");
        File script = new File(projectPath, "test_asr.py");

        if (!python.exists()) {
            throw new IOException("找不到 Python 執行檔：" + python.getAbsolutePath());
        }
        if (!script.exists()) {
            throw new IOException("找不到腳本：" + script.getAbsolutePath());
        }

        ProcessBuilder pb = new ProcessBuilder(
                python.getAbsolutePath(),
                "-u",                       // 關閉輸出緩衝，即時取得輸出
                script.getAbsolutePath()
        );
        pb.directory(new File(projectPath));
        pb.redirectErrorStream(true);
        pb.environment().put("PYTHONIOENCODING", "utf-8"); // 確保輸出為 UTF-8

        Process process = pb.start();
        String recognizedText = null;

        try (BufferedReader reader = new BufferedReader(
                new InputStreamReader(process.getInputStream(), StandardCharsets.UTF_8))) {

            String line;
            while ((line = reader.readLine()) != null) {
                if (line.startsWith(RESULT_PREFIX)) {
                    recognizedText = line.substring(RESULT_PREFIX.length()).trim();
                    System.out.println("辨識結果：" + recognizedText);
                } else {
                    System.out.println("[Python] " + line);
                }
            }
        }

        int exitCode = process.waitFor();
        System.out.println("Python 程式結束，代碼：" + exitCode);

        if (exitCode != 0) {
            throw new IOException("Python 執行失敗，代碼：" + exitCode);
        }
        return recognizedText;
    }
}
