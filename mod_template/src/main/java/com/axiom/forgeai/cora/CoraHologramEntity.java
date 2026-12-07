package com.axiom.forgeai.cora;

import net.minecraft.core.BlockPos;

/**
 * Docked translucent cyan/amber-rimmed hologram form
 * (reference: docs/assets/cora/cora_human_form_holograph.jpg)
 * with floating holo-UI panels (RenderType.entityTranslucentEmissive).
 */
public final class CoraHologramEntity {
    private final BlockPos emitterPos;
    private final CoraStateMachine state;

    public CoraHologramEntity(BlockPos emitterPos, CoraStateMachine state) {
        this.emitterPos = emitterPos;
        this.state = state;
    }

    public void tick() {
        state.tick();
    }

    public BlockPos getEmitterPos() { return emitterPos; }
    public CoraStateMachine getState() { return state; }
}
