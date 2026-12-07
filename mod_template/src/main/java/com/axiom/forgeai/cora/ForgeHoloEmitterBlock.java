package com.axiom.forgeai.cora;

import net.minecraft.core.BlockPos;

/**
 * Placeable circular metallic floor projector disc for airship bridges and Forge workshops.
 * Right-clicking or issuing `/cora dock` docks CoraBotEntity into CoraHologramEntity.
 */
public final class ForgeHoloEmitterBlock {
    private final BlockPos pos;
    private boolean active = false;

    public ForgeHoloEmitterBlock(BlockPos pos) {
        this.pos = pos;
    }

    public CoraHologramEntity dock(CoraBotEntity bot) {
        this.active = true;
        bot.getState().onEvent("cora_dock");
        return new CoraHologramEntity(pos, bot.getState());
    }

    public void undock(CoraBotEntity bot) {
        this.active = false;
        bot.getState().onEvent("cora_follow");
    }

    public boolean isActive() { return active; }
    public BlockPos getPos() { return pos; }
}
