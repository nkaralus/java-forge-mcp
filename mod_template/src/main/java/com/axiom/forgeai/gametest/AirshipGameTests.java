package com.axiom.forgeai.gametest;

import com.axiom.forgeai.ForgeAiMod;
import com.axiom.forgeai.airship.AirshipController;
import com.axiom.forgeai.airship.AirshipVoxelDAG;
import com.axiom.forgeai.combat.BroadsideBallistics;
import net.minecraft.core.Direction;
import net.minecraft.gametest.framework.GameTest;
import net.minecraft.gametest.framework.GameTestHelper;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.phys.Vec3;
import net.neoforged.neoforge.gametest.GameTestHolder;
import net.neoforged.neoforge.gametest.PrefixGameTestTemplate;

@GameTestHolder(ForgeAiMod.MOD_ID)
@PrefixGameTestTemplate(false)
public final class AirshipGameTests {
    private AirshipGameTests() {}

    @GameTest(template = "empty")
    public static void ssvdagCaptureAndDamage(GameTestHelper helper) {
        AirshipVoxelDAG dag = new AirshipVoxelDAG(16, 16, 16);
        dag.setVoxel(1, 1, 1, Blocks.OAK_PLANKS.defaultBlockState(), (short) 10);
        helper.assertTrue(dag.getBlockCount() == 1, "Expected 1 voxel in SSVDAG");
        boolean breached = dag.damageVoxel(1, 1, 1, (short) 10);
        helper.assertTrue(breached && dag.getBlockCount() == 0, "Expected voxel breach");
        helper.succeed();
    }

    @GameTest(template = "empty")
    public static void dock90AndBroadsideNoSelfDamage(GameTestHelper helper) {
        AirshipController ctrl = new AirshipController(new Vec3(0, 80, 0));
        ctrl.tick(1.0f, 35.0f);
        Direction berth = ctrl.dock90();
        helper.assertTrue(ctrl.getVelocity().equals(Vec3.ZERO), "Docking must zero velocity");
        helper.assertTrue(berth != null, "Docking must return cardinal Direction");

        var volley = BroadsideBallistics.computeBroadsideVolley(
                "frigate_1", ctrl.getPosition(), Vec3.ZERO, ctrl.getYawDegrees(), true, 3, 2.0);
        helper.assertTrue(volley.size() == 3, "Expected 3 staggered shots");
        helper.assertFalse(BroadsideBallistics.canDamageShip(volley.get(0), "frigate_1"),
                "Own-ship broadside must never self-damage");
        helper.succeed();
    }
}
