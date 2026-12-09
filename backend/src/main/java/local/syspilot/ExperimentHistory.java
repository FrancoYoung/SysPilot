package local.syspilot;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.DriverManager;
import java.sql.SQLException;
import java.util.ArrayList;
import java.util.Map;
import java.util.UUID;
import org.springframework.scheduling.annotation.EnableScheduling;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

@RestController
@EnableScheduling
class ExperimentHistory {
    private final ObjectMapper mapper;
    private final Path data = Path.of(System.getProperty("syspilot.data",
        Files.isDirectory(Path.of("backend", "src")) ? ".syspilot" : "../.syspilot")).toAbsolutePath().normalize();

    ExperimentHistory(ObjectMapper mapper) {
        this.mapper = mapper;
    }

    @Scheduled(fixedDelay = 5000)
    synchronized void collect() throws IOException, SQLException {
        Path inbox = data.resolve("pending");
        if (!Files.isDirectory(inbox)) return;
        try (var files = Files.newDirectoryStream(inbox, "*.json")) {
            for (Path file : files) {
                if (!Files.isRegularFile(file, java.nio.file.LinkOption.NOFOLLOW_LINKS)) continue;
                JsonNode record;
                String id;
                try {
                    record = mapper.readTree(file.toFile());
                    id = UUID.fromString(record.path("record_id").asText()).toString();
                    UUID.fromString(record.path("id").asText());
                    if (!record.path("samples").isObject() || !record.path("targets").isArray()) continue;
                } catch (com.fasterxml.jackson.core.JsonProcessingException | IllegalArgumentException invalid) {
                    // 保留异常文件供检查，不阻塞其他实验入库。
                    continue;
                }
                if (!file.getFileName().toString().equals(id + ".json")) continue;
                try (var db = open(); var insert = db.prepareStatement(
                        "MERGE INTO experiments (id, experiment_id, finished, payload) KEY(id) VALUES (?, ?, ?, ?)")) {
                    insert.setString(1, id);
                    insert.setString(2, record.path("id").asText());
                    insert.setString(3, record.path("finished").asText());
                    insert.setString(4, mapper.writeValueAsString(record));
                    insert.executeUpdate();
                }
                Files.deleteIfExists(file);
            }
        }
    }

    private java.sql.Connection open() throws SQLException, IOException {
        Files.createDirectories(data);
        var db = DriverManager.getConnection("jdbc:h2:file:" + data.resolve("history"));
        try (var sql = db.createStatement()) {
            sql.execute("CREATE TABLE IF NOT EXISTS experiments (id VARCHAR(36) PRIMARY KEY, " +
                "experiment_id VARCHAR(36), finished VARCHAR(40), payload CLOB)");
            sql.execute("CREATE INDEX IF NOT EXISTS by_finish ON experiments(finished)");
        } catch (SQLException error) {
            db.close();
            throw error;
        }
        return db;
    }

    @GetMapping("/api/history")
    synchronized Map<String, Object> history(@RequestParam(defaultValue = "0") int offset,
            @RequestParam(defaultValue = "12") int limit, @RequestParam(defaultValue = "") String id)
            throws IOException, SQLException {
        collect();
        limit = Math.clamp(limit, 1, 100);
        var rows = new ArrayList<JsonNode>();
        try (var db = open(); var query = db.prepareStatement(
                "SELECT payload FROM experiments WHERE experiment_id LIKE ? ORDER BY finished DESC, id LIMIT ? OFFSET ?")) {
            query.setString(1, id.trim().toLowerCase(java.util.Locale.ROOT) + "%");
            query.setInt(2, limit + 1);
            query.setInt(3, Math.max(0, offset));
            try (var results = query.executeQuery()) {
                while (results.next()) rows.add(mapper.readTree(results.getString(1)));
            }
        }
        return Map.of("items", rows.subList(0, Math.min(rows.size(), limit)), "more", rows.size() > limit);
    }
}
