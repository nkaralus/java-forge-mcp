package com.axiom.forgeai.cora;

import com.axiom.forgeai.telemetry.TelemetryBridge;
import com.mojang.brigadier.CommandDispatcher;
import com.mojang.brigadier.arguments.StringArgumentType;
import net.minecraft.commands.CommandSourceStack;
import net.minecraft.commands.Commands;
import net.minecraft.network.chat.Component;
import net.minecraft.server.MinecraftServer;

import java.util.Set;
import java.util.concurrent.CompletableFuture;
import java.util.function.Consumer;

/**
 * Virtual-thread bridge for `/cora <msg>` and `/cora idea <thought>` -> Qwen 3B (:8082)
 * constrained by a strict mule-protocol JSON slot frame:
 *   {mood, form, reply, action_op, idea_tag, payload}
 */
public final class CoraMuleBridge {
    public static final Set<String> ALLOWED_OPS = Set.of(
            "NONE", "SAVE_IDEA_TO_RAG", "RUN_BLUEPRINT", "INSPECT_SHIP", "SWITCH_FORM"
    );

    private CoraMuleBridge() {}

    public static void registerCommands(CommandDispatcher<CommandSourceStack> dispatcher, CoraBotEntity bot) {
        dispatcher.register(
            Commands.literal("cora")
                .then(Commands.literal("dock").executes(ctx -> {
                    bot.getState().onEvent("cora_dock");
                    ctx.getSource().sendSuccess(() -> Component.literal("[Cora] Docked in Hologram Form."), false);
                    return 1;
                }))
                .then(Commands.literal("follow").executes(ctx -> {
                    bot.getState().onEvent("cora_follow");
                    ctx.getSource().sendSuccess(() -> Component.literal("[Cora] Following in Drone Form."), false);
                    return 1;
                }))
                .then(Commands.argument("msg", StringArgumentType.greedyString())
                    .executes(ctx -> {
                        String msg = StringArgumentType.getString(ctx, "msg");
                        CommandSourceStack src = ctx.getSource();
                        askCora(src.getServer(), bot, msg, reply ->
                                src.sendSuccess(() -> Component.literal("[Cora] " + reply), false));
                        return 1;
                    }))
        );
    }

    public static CompletableFuture<Void> askCora(
            MinecraftServer server, CoraBotEntity bot, String userMsg, Consumer<String> onReply) {
        String stateJson = "{\"form\":\"" + bot.getState().getForm().name()
                + "\",\"mood\":\"" + bot.getState().getMood().name() + "\"}";
        return TelemetryBridge.queryTelemetryBrain(server, userMsg, stateJson, onReply);
    }
}
