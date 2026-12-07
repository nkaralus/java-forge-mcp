// NeoForge 1.21.1 Mojang-mapped TelemetryBridge slot template
// Transport: virtual_thread_http_client -> http://127.0.0.1:8082/v1/chat/completions
package com.axiom.forgeai.generated;

import com.axiom.forgeai.telemetry.TelemetryBridge;
import net.minecraft.server.MinecraftServer;

public final class {{CLASS_NAME}} {
    private {{CLASS_NAME}}() {}

    public static void onTrigger(MinecraftServer server, String npcId, String worldStateJson) {
        TelemetryBridge.onCrewTickOrCommand(server, npcId, worldStateJson, reply -> {
            // Marshaled onto server tick thread via server.execute(...)
        });
    }
}
