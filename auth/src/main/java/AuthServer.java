import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.DeserializationFeature;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;

import javax.crypto.SecretKeyFactory;
import javax.crypto.spec.PBEKeySpec;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.security.MessageDigest;
import java.time.Instant;
import java.util.Locale;
import java.util.Map;

public final class AuthServer {
    private static final ObjectMapper JSON = new ObjectMapper()
            .enable(DeserializationFeature.FAIL_ON_TRAILING_TOKENS);
    public static void main(String[] args) throws Exception {
        AuthStore store = AuthStore.open();
        int port = Integer.parseInt(System.getenv().getOrDefault("PORT", "8001"));
        var server = HttpServer.create(new InetSocketAddress("0.0.0.0", port), 0);
        server.createContext("/", exchange -> serve(exchange, store));
        server.start();
        System.out.println("Auth API listening on " + port);
    }

    static byte[] derive(String password, byte[] salt) throws Exception {
        var spec = new PBEKeySpec(password.toCharArray(), salt, 600000, 256);
        try {
            return SecretKeyFactory.getInstance("PBKDF2WithHmacSHA256")
                    .generateSecret(spec).getEncoded();
        } finally {
            spec.clearPassword();
        }
    }

    private static void serve(HttpExchange exchange, AuthStore store) throws IOException {
        try (exchange) {
            try {
                String path = exchange.getRequestURI().getPath();
                switch (path) {
                    case "/health" -> {
                        if (!method(exchange, "GET")) return;
                        store.health();
                        reply(exchange, 200, Map.of("service", "auth", "status", "ok"));
                    }
                    case "/login" -> {
                        if (method(exchange, "POST")) login(exchange, store);
                    }
                    default -> reply(exchange, 404, Map.of("error", "Route not found"));
                }
            } catch (JsonProcessingException error) {
                reply(exchange, 400, Map.of("error", "Invalid JSON body"));
            } catch (IOException error) {
                throw error;
            } catch (Exception error) {
                System.err.println(error);
                reply(exchange, 500, Map.of("error", "Internal server error"));
            }
        }
    }

    private static boolean method(HttpExchange exchange, String expected) throws IOException {
        if (exchange.getRequestMethod().equals(expected)) return true;
        exchange.getResponseHeaders().set("Allow", expected);
        reply(exchange, 405, Map.of("error", "Method not allowed"));
        return false;
    }

    private static void login(HttpExchange exchange, AuthStore store) throws Exception {
        byte[] body = exchange.getRequestBody().readNBytes(65537);
        if (body.length > 65536) {
            reply(exchange, 413, Map.of("error", "JSON body too large"));
            return;
        }
        JsonNode data = JSON.readTree(body);
        if (data == null || !data.isObject() || !data.path("email").isTextual()
                || !data.path("password").isTextual()) {
            reply(exchange, 400, Map.of("error", "Email and password are required"));
            return;
        }
        String email = data.get("email").asText().strip().toLowerCase(Locale.ROOT);
        String password = data.get("password").asText();
        if (email.isEmpty() || email.length() > 254 || password.isEmpty() || password.length() > 256) {
            reply(exchange, 400, Map.of("error", "Invalid email or password"));
            return;
        }

        var stored = store.credential(email);
        byte[] salt = stored == null ? new byte[16] : stored.salt();
        byte[] expected = stored == null ? new byte[32] : stored.hash();
        boolean valid = MessageDigest.isEqual(derive(password, salt), expected) && stored != null;
        store.record(email, valid, Instant.now().toString());
        reply(exchange, valid ? 200 : 401, Map.of("valid", valid));
    }

    private static void reply(HttpExchange exchange, int status, Map<String, ?> data) throws IOException {
        System.out.printf("%s %d%n", exchange.getRequestMethod(), status);
        byte[] json = JSON.writeValueAsBytes(data);
        exchange.getResponseHeaders().set("Content-Type", "application/json; charset=utf-8");
        exchange.sendResponseHeaders(status, json.length);
        exchange.getResponseBody().write(json);
    }
}
