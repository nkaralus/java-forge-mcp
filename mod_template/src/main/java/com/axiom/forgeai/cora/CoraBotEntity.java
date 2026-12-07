package com.axiom.forgeai.cora;

import net.minecraft.world.phys.Vec3;

/**
 * Mobile spherical drone form (reference: docs/assets/cora/cora_bot.jpg).
 * Brushed steel/white shell, gold trim rings, cyan micro-LEDs, lower thruster particles,
 * and animated amber dot-matrix visor expressions.
 */
public final class CoraBotEntity {
    private final CoraStateMachine state = new CoraStateMachine();
    private Vec3 position;
    private float orbitPhase = 0.0f;

    public CoraBotEntity(Vec3 startPos) {
        this.position = startPos;
    }

    public void tickFollowOrOrbit(Vec3 anchorPos, boolean orbitHelm) {
        state.tick();
        if (state.getForm() != CoraStateMachine.Form.DRONE) {
            return;
        }
        orbitPhase = (orbitPhase + 0.08f) % (float) (Math.PI * 2.0);
        double radius = orbitHelm ? 2.2 : 1.4;
        double bob = Math.sin(orbitPhase * 2.0) * 0.15;
        this.position = new Vec3(
                anchorPos.x + Math.cos(orbitPhase) * radius,
                anchorPos.y + 1.6 + bob,
                anchorPos.z + Math.sin(orbitPhase) * radius
        );
    }

    public CoraStateMachine getState() { return state; }
    public Vec3 getPosition() { return position; }
}
