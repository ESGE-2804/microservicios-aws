import software.amazon.awssdk.core.SdkBytes;
import software.amazon.awssdk.services.dynamodb.DynamoDbClient;
import software.amazon.awssdk.services.dynamodb.model.AttributeValue;

import java.nio.file.Files;
import java.nio.file.Path;
import java.security.SecureRandom;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.SQLException;
import java.util.Locale;
import java.util.Map;
import java.util.UUID;

interface AuthStore {
    record Credential(byte[] salt, byte[] hash) {}

    void health() throws SQLException;
    Credential credential(String email) throws SQLException;
    void record(String email, boolean valid, String attemptedAt) throws SQLException;

    static AuthStore open() throws Exception {
        return switch (System.getenv().getOrDefault("DB_BACKEND", "sqlite")) {
            case "sqlite" -> new SqliteAuth(System.getenv().getOrDefault("DB_PATH", "auth.db"));
            case "dynamodb" -> {
                String table = System.getenv("DYNAMODB_TABLE");
                if (table == null || table.isBlank()) throw new IllegalArgumentException("DYNAMODB_TABLE is required");
                yield new DynamoAuth(DynamoDbClient.create(), table);
            }
            default -> throw new IllegalArgumentException("Unsupported DB_BACKEND");
        };
    }
}

final class SqliteAuth implements AuthStore {
    private final String database;

    SqliteAuth(String database) throws Exception {
        this.database = database;
        Files.createDirectories(Path.of(database).toAbsolutePath().getParent());
        try (var db = connect(); var statement = db.createStatement()) {
            statement.executeUpdate("""
                    CREATE TABLE IF NOT EXISTS credentials (
                        email TEXT PRIMARY KEY, salt BLOB NOT NULL, password_hash BLOB NOT NULL
                    )""");
            statement.executeUpdate("""
                    CREATE TABLE IF NOT EXISTS login_attempts (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        email TEXT NOT NULL, valid INTEGER NOT NULL CHECK (valid IN (0, 1)),
                        attempted_at TEXT NOT NULL
                    )""");
            String email = System.getenv().getOrDefault("AUTH_DEMO_EMAIL", "demo@example.test")
                    .strip().toLowerCase(Locale.ROOT);
            String password = System.getenv().getOrDefault("AUTH_DEMO_PASSWORD", "Demo-2026!");
            if (credential(email) == null) {
                byte[] salt = new byte[16];
                new SecureRandom().nextBytes(salt);
                try (var seed = db.prepareStatement("INSERT OR IGNORE INTO credentials VALUES (?, ?, ?)")) {
                    seed.setString(1, email);
                    seed.setBytes(2, salt);
                    seed.setBytes(3, AuthServer.derive(password, salt));
                    seed.executeUpdate();
                }
            }
        }
    }

    private Connection connect() throws SQLException {
        return DriverManager.getConnection("jdbc:sqlite:" + database + "?busy_timeout=5000");
    }

    public void health() throws SQLException {
        try (var db = connect(); var statement = db.createStatement();
             var result = statement.executeQuery("SELECT 1 FROM credentials LIMIT 1")) {
            result.next();
        }
    }

    public Credential credential(String email) throws SQLException {
        try (var db = connect();
             var query = db.prepareStatement("SELECT salt, password_hash FROM credentials WHERE email = ?")) {
            query.setString(1, email);
            try (var result = query.executeQuery()) {
                return result.next() ? new Credential(result.getBytes("salt"), result.getBytes("password_hash")) : null;
            }
        }
    }

    public void record(String email, boolean valid, String attemptedAt) throws SQLException {
        try (var db = connect(); var insert = db.prepareStatement(
                "INSERT INTO login_attempts (email, valid, attempted_at) VALUES (?, ?, ?)")) {
            insert.setString(1, email);
            insert.setInt(2, valid ? 1 : 0);
            insert.setString(3, attemptedAt);
            insert.executeUpdate();
        }
    }
}

record DynamoAuth(DynamoDbClient client, String table) implements AuthStore {
    private static AttributeValue text(String value) {
        return AttributeValue.fromS(value);
    }

    public void health() {
        client.describeTable(builder -> builder.tableName(table));
    }

    public Credential credential(String email) {
        var response = client.getItem(builder -> builder.tableName(table).consistentRead(true)
                .key(Map.of("id", text("credential#" + email))));
        if (!response.hasItem()) return null;
        SdkBytes salt = response.item().get("salt").b();
        SdkBytes hash = response.item().get("password_hash").b();
        return new Credential(salt.asByteArray(), hash.asByteArray());
    }

    public void record(String email, boolean valid, String attemptedAt) {
        client.putItem(builder -> builder.tableName(table).item(Map.of(
                "id", text("attempt#" + UUID.randomUUID()),
                "email", text(email),
                "valid", AttributeValue.fromBool(valid),
                "attempted_at", text(attemptedAt)
        )).conditionExpression("attribute_not_exists(id)"));
    }
}
