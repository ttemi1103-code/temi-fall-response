import java.io.BufferedReader;
import java.io.File;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;

public class ASRRunner {
    public static void main(String[] args) {
        try {
            String projectPath = System.getProperty("user.home") + "/asr-project";

            ProcessBuilder pb = new ProcessBuilder(
                    projectPath + "/.venv/bin/python",
                    projectPath + "/test_asr.py"
            );

            pb.directory(new File(projectPath));
            pb.redirectErrorStream(true);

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
