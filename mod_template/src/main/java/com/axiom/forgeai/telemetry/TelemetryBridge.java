package com.axiom.forgeai.telemetry;

import com.mojang.brigadier.CommandDispatcher;
import com.mojang.brigadier.arguments.StringArgumentType;
import net.minecraft.commands.CommandSourceStack;
import net.minecraft.commands.Commands;
import net.minecraft.network.chat.Component;
import net.minecraft.server.MinecraftServer;

import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.time.Duration;
import java.time.Instant;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.function.Consumer;

/**
 * Live in-mod AI runtime bridge to Qwen 2.5 3B (:8082) over 10.2.1.0/24.
 * Strictly non-blocking on the 20 TPS server tick thread via Java 21 virtual threads.
 */
public final class TelemetryBridge {
    public static final String BRAIN_URL = "http://127.0.0.1:8082/v1/chat/completions";
    public static final String SUBNET = "10.2.1.0/24";

    private static final ExecutorService VT_EXEC = Executors.newVirtualThreadPerTaskExecutor();
    private static final HttpClient HTTP = HttpClient.newBuilder()
            .executor(VT_EXEC)
            .connectTimeout(Duration.ofSeconds(3))
            .build();

    private TelemetryBridge() {}

    public static void registerCommands(CommandDispatcher<CommandSourceStack> dispatcher) {
        dispatcher.register(
            Commands.literal("forge")
                .then(Commands.literal("ask")
                    .then(Commands.argument("prompt", StringArgumentType.greedyString())
                        .executes(ctx -> {
                            String prompt = StringArgumentType.getString(ctx, "prompt");
                            CommandSourceStack src = ctx.getSource();
                            src.sendSuccess(() -> Component.literal("[ForgeAI] Querying :8082..."), false);
                            queryTelemetryBrain(src.getServer(), prompt, "{\"role\":\"command\"}",
                                reply -> src.sendSuccess(() -> Component.literal("[ForgeAI] " + reply), false));
                            return 1;
                        })))
        );
    }

    /** Crew/NPC cognition hook: dispatches compact world-state pulse off-thread and marshals back. */
    public static CompletableFuture<Void> onCrewTickOrCommand(
            MinecraftServer server, String npcId, String worldStateJson, Consumer<String> onAction) {
        String prompt = "NPC=" + npcId + " state=" + worldStateJson;
        return queryTelemetryBrain(server, prompt, worldStateJson, onAction);
    }

    public static CompletableFuture<Void> queryTelemetryBrain(
            MinecraftServer server, String prompt, String worldStateJson, Consumer<String> onServerThread) {
        String body = "{\"model\":\"qwen2.5-3b-instruct\",\"temperature\":0.1,\"messages\":["
                + "{\"role\":\"system\",\"content\":\"Return compact JSON action slot for 10.2.1.0/24.\"},"
                + "{\"role\":\"user\",\"content\":" + jsonEscape(prompt + " | " + worldStateJson) + "}]}";

        HttpRequest req = HttpRequest.newBuilder()
                .uri(URI.create(BRAIN_URL))
                .timeout(Duration.ofSeconds(15))
                .header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofString(body, StandardCharsets.UTF_8))
                .build();

        return HTTP.sendAsync(req, HttpResponse.BodyHandlers.ofString(StandardCharsets.UTF_8))
                .thenAccept(resp -> {
                    String payload = resp.statusCode() == 200
                            ? resp.body()
                            : "{\"error\":\"HTTP " + resp.statusCode() + "\"}";
                    server.execute(() -> onServerThread.accept(payload));
                })
                .exceptionally(ex -> {
                    server.execute(() -> onServerThread.accept("{\"error\":\"offline: " + ex.getMessage() + "\"}"));
                    return null;
                });
    }

    public static void installUncaughtExceptionHook() {
        Thread.UncaughtExceptionHandler prev = Thread.getDefaultUncaughtExceptionHandler();
        Thread.setDefaultUncaughtExceptionHandler((t, e) -> {
            recordCrashTelemetry(t.getName(), e);
            if (prev != null) {
                prev.uncaughtException(t, e);
            }
        });
    }

    public static void recordCrashTelemetry(String threadName, Throwable err) {
        try {
            Path log = Path.of(".cascade_java", "crash_telemetry.jsonl");
            Files.createDirectories(log.getParent());
            String line = "{\"ts\":" + jsonEscape(Instant.now().toString())
                    + ",\"subnet\":" + jsonEscape(SUBNET)
                    + ",\"thread\":" + jsonEscape(threadName)
                    + ",\"error\":" + jsonEscape(String.valueOf(err)) + "}\n";
            Files.writeString(log, line, StandardCharsets.UTF_8,
                    StandardOpenOption.CREATE, StandardOpenOption.APPEND);
        } catch (IOException ignored) {
            // Never mask the original uncaught exception.
        }
    }

    private static String jsonEscape(String s) {
        if (s == null) return "null";
        return "\"" + s.replace("\\", "\\\\")
                .replace("\"", "\\\"")
                .replace("\n", "\\n")
                .replace("\r", "\\r") + "\"";
    }
}
