package com.axiom.forgeai;

import com.axiom.forgeai.telemetry.TelemetryBridge;
import net.minecraft.resources.ResourceLocation;
import net.neoforged.bus.api.IEventBus;
import net.neoforged.fml.common.Mod;
import net.neoforged.neoforge.common.NeoForge;
import net.neoforged.neoforge.event.RegisterCommandsEvent;

@Mod(ForgeAiMod.MOD_ID)
public final class ForgeAiMod {
    public static final String MOD_ID = "forgeai";

    public static ResourceLocation id(String path) {
        return ResourceLocation.fromNamespaceAndPath(MOD_ID, path);
    }

    public ForgeAiMod(IEventBus modEventBus) {
        TelemetryBridge.installUncaughtExceptionHook();
        NeoForge.EVENT_BUS.addListener(this::onRegisterCommands);
    }

    private void onRegisterCommands(RegisterCommandsEvent event) {
        TelemetryBridge.registerCommands(event.getDispatcher());
    }
}
