package com.axiom.forgeai.airship;

import net.minecraft.core.Direction;
import net.minecraft.world.phys.Vec3;

/**
 * Airship flight controller: non-full BlockState batching, 3rd-person chase camera offset,
 * Level Altitude Hold, Cruise Mode, and 90-degree cardinal docking.
 */
public final class AirshipController {
    private Vec3 position;
    private Vec3 velocity = Vec3.ZERO;
    private float yawDegrees = 0.0f;
    private boolean levelHold = true;
    private boolean cruiseMode = false;
    private double targetAltitude;

    public AirshipController(Vec3 startPos) {
        this.position = startPos;
        this.targetAltitude = startPos.y;
    }

    public void tick(float throttleInput, float steerInput) {
        yawDegrees = (yawDegrees + steerInput * 2.5f) % 360.0f;
        double rad = Math.toRadians(yawDegrees);
        double effectiveThrottle = cruiseMode ? Math.max(0.5, throttleInput) : throttleInput;
        double vx = -Math.sin(rad) * effectiveThrottle * 0.6;
        double vz = Math.cos(rad) * effectiveThrottle * 0.6;
        double vy = levelHold ? (targetAltitude - position.y) * 0.15 : 0.0;
        velocity = new Vec3(vx, vy, vz);
        position = position.add(velocity);
    }

    /** Snap yaw to nearest 90-degree cardinal berth and zero velocity. */
    public Direction dock90() {
        int quad = Math.round(yawDegrees / 90.0f) & 3;
        yawDegrees = quad * 90.0f;
        velocity = Vec3.ZERO;
        return switch (quad) {
            case 1 -> Direction.WEST;
            case 2 -> Direction.NORTH;
            case 3 -> Direction.EAST;
            default -> Direction.SOUTH;
        };
    }

    public Vec3 getChaseCameraOffset(double distance, double height) {
        double rad = Math.toRadians(yawDegrees);
        return new Vec3(Math.sin(rad) * distance, height, -Math.cos(rad) * distance);
    }

    public void setLevelHold(boolean enabled) {
        this.levelHold = enabled;
        if (enabled) this.targetAltitude = position.y;
    }

    public void setCruiseMode(boolean enabled) { this.cruiseMode = enabled; }
    public Vec3 getPosition() { return position; }
    public Vec3 getVelocity() { return velocity; }
    public float getYawDegrees() { return yawDegrees; }
}
