import java.io.BufferedReader;
import java.io.File;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;

public class ASRRunner {
    public static void main(String[] args) {
        try {
            File projectDir = new File(System.getProperty("user.home"), "asr-project");

            // Windows 的虛擬環境在 .venv\Scripts，macOS／Linux 在 .venv/bin
            boolean isWindows = System.getProperty("os.name").toLowerCase().contains("win");
            File python = isWindows
                    ? new File(projectDir, ".venv\\Scripts\\python.exe")
                    : new File(projectDir, ".venv/bin/python");
            File script = new File(projectDir, "test_asr.py");

            ProcessBuilder pb = new ProcessBuilder(
                    python.getAbsolutePath(),
                    script.getAbsolutePath()
            );

            pb.directory(projectDir);
            pb.redirectErrorStream(true);
            // Windows 預設用 cp950 輸出，改成 UTF-8 中文才不會亂碼
            pb.environment().put("PYTHONIOENCODING", "utf-8");

            Process process = pb.start();

            BufferedReader reader = new BufferedReader(
                    new InputStreamReader(
                            process.getInputStream(),
                            StandardCharsets.UTF_8
                    )
            );

            String line;

            while ((line = reader.readLine()) != null) {
                if (line.startsWith("ASR_RESULT:")) {
                    String recognizedText =
                            line.substring("ASR_RESULT:".length()).trim();

                    System.out.println("辨識結果：" + recognizedText);
                } else {
                    System.out.println("[Python] " + line);
                }
            }

            int exitCode = process.waitFor();
            System.out.println("Python 程式結束，代碼：" + exitCode);

        } catch (Exception e) {
            e.printStackTrace();
        }
    }
}
