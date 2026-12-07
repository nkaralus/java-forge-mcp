// NeoForge 1.21.1 Mojang-mapped Cora Companion slot template (10.2.1.32..34)
package com.axiom.forgeai.generated;

import com.axiom.forgeai.cora.CoraBotEntity;
import com.axiom.forgeai.cora.CoraMuleBridge;
import com.axiom.forgeai.cora.CoraStateMachine;
import net.minecraft.server.MinecraftServer;

public final class {{CLASS_NAME}} {
    private {{CLASS_NAME}}() {}

    public static void onCoraChat(MinecraftServer server, CoraBotEntity bot, String message) {
        bot.getState().onEvent("cora_chat");
        CoraMuleBridge.askCora(server, bot, message, reply -> {
            // Marshaled onto server tick thread via server.execute(...)
        });
    }

    public static void setEmotionAndForm(CoraBotEntity bot, CoraStateMachine.Mood mood, CoraStateMachine.Form form) {
        bot.getState().switchForm(form);
        bot.getState().setMood(mood, 100);
    }
}
