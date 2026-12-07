package com.axiom.forgeai.combat;

import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.List;

/**
 * Staggered port/starboard broadside ballistics:
 * v_proj = v_ship + v_muzzle, with zero self-damage to own hull.
 */
public final class BroadsideBallistics {
    public record VolleyShot(Vec3 origin, Vec3 velocity, int delayTicks, String ownerShipId) {}

    private BroadsideBallistics() {}

    public static List<VolleyShot> computeBroadsideVolley(
            String shipId,
            Vec3 shipPos,
            Vec3 shipVelocity,
            float shipYawDeg,
            boolean starboard,
            int cannonCount,
            double muzzleSpeed) {
        double sideAngle = Math.toRadians(shipYawDeg + (starboard ? 90.0 : -90.0));
        Vec3 muzzleDir = new Vec3(-Math.sin(sideAngle), 0.08, Math.cos(sideAngle)).normalize();
        Vec3 vProj = shipVelocity.add(muzzleDir.scale(muzzleSpeed));

        List<VolleyShot> shots = new ArrayList<>(cannonCount);
        for (int i = 0; i < cannonCount; i++) {
            Vec3 offset = muzzleDir.scale(2.5);
            shots.add(new VolleyShot(shipPos.add(offset), vProj, i * 2, shipId));
        }
        return shots;
    }

    public static boolean canDamageShip(VolleyShot shot, String targetShipId) {
        return !shot.ownerShipId().equals(targetShipId);
    }
}
