package com.axiom.forgeai.airship;

import net.minecraft.world.level.block.state.BlockState;

import java.util.ArrayList;
import java.util.List;

/**
 * Sparse Set Voxel DAG (SSVDAG) + 64-bit Z-slice bitboard storage.
 * Supports up to 4,500 blocks (Fighter 485, Corvette 1,606, Frigate 3,724)
 * with zero per-tick BlockPos allocation churn.
 */
public final class AirshipVoxelDAG {
    public static final int MAX_BLOCKS = 4500;
    public static final int FIGHTER_TIER = 485;
    public static final int CORVETTE_TIER = 1606;
    public static final int FRIGATE_TIER = 3724;

    private final int sizeX;
    private final int sizeY;
    private final int sizeZ;
    private final long[] zSliceBitboard;
    private final List<BlockState> palette = new ArrayList<>();
    private final short[] paletteIndices;
    private final short[] voxelHp;
    private int blockCount = 0;

    public AirshipVoxelDAG(int sizeX, int sizeY, int sizeZ) {
        if (sizeX <= 0 || sizeY <= 0 || sizeZ <= 0 || sizeZ > 64) {
            throw new IllegalArgumentException("Invalid SSVDAG bounds (sizeZ <= 64)");
        }
        this.sizeX = sizeX;
        this.sizeY = sizeY;
        this.sizeZ = sizeZ;
        this.zSliceBitboard = new long[sizeX * sizeY];
        int cap = sizeX * sizeY * sizeZ;
        this.paletteIndices = new short[cap];
        this.voxelHp = new short[cap];
        java.util.Arrays.fill(this.paletteIndices, (short) -1);
    }

    public boolean setVoxel(int x, int y, int z, BlockState state, short hp) {
        if (x < 0 || x >= sizeX || y < 0 || y >= sizeY || z < 0 || z >= sizeZ) return false;
        int idx = (x * sizeY + y) * sizeZ + z;
        boolean wasEmpty = paletteIndices[idx] < 0;
        if (wasEmpty && blockCount >= MAX_BLOCKS) {
            throw new IllegalStateException("SSVDAG capture limit exceeded: " + MAX_BLOCKS);
        }
        int pIdx = palette.indexOf(state);
        if (pIdx < 0) {
            pIdx = palette.size();
            palette.add(state);
        }
        paletteIndices[idx] = (short) pIdx;
        voxelHp[idx] = hp;
        zSliceBitboard[x * sizeY + y] |= (1L << z);
        if (wasEmpty) blockCount++;
        return true;
    }

    public boolean damageVoxel(int x, int y, int z, short dmg) {
        int idx = (x * sizeY + y) * sizeZ + z;
        if (paletteIndices[idx] < 0) return false;
        int nextHp = voxelHp[idx] - dmg;
        if (nextHp <= 0) {
            paletteIndices[idx] = -1;
            voxelHp[idx] = 0;
            zSliceBitboard[x * sizeY + y] &= ~(1L << z);
            blockCount--;
            return true; // breached
        }
        voxelHp[idx] = (short) nextHp;
        return false;
    }

    public void repairVoxel(int x, int y, int z, short heal, short maxHp) {
        int idx = (x * sizeY + y) * sizeZ + z;
        if (paletteIndices[idx] >= 0) {
            voxelHp[idx] = (short) Math.min(maxHp, voxelHp[idx] + heal);
        }
    }

    public int getBlockCount() { return blockCount; }
    public long getZColumnMask(int x, int y) { return zSliceBitboard[x * sizeY + y]; }
    public List<BlockState> getPalette() { return palette; }
}
