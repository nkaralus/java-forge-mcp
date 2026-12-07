package com.axiom.forgeai.cora;

/**
 * Deterministic 20 TPS state machine for Cora's dual-form & emotional visor presets.
 * 90% of movement, visor animations, and emotional reactions run here with zero LLM calls.
 */
public final class CoraStateMachine {
    public enum Form { DRONE, HOLOGRAM }
    public enum Mood {
        IDLE_SMILE,
        CURIOUS,
        FOCUSED_SCAN,
        BUILDING_HYPED,
        PROUD,
        ALERT_WARNING
    }

    private Form form = Form.DRONE;
    private Mood mood = Mood.IDLE_SMILE;
    private int moodTicksRemaining = 0;

    public void onEvent(String eventKey) {
        switch (eventKey) {
            case "cora_dock" -> { form = Form.HOLOGRAM; setMood(Mood.FOCUSED_SCAN, 100); }
            case "cora_follow" -> { form = Form.DRONE; setMood(Mood.IDLE_SMILE, 60); }
            case "broadside_combat", "hull_breach" -> setMood(Mood.ALERT_WARNING, 120);
            case "block_building", "run_blueprint" -> setMood(Mood.BUILDING_HYPED, 100);
            case "inspect_ship" -> setMood(Mood.FOCUSED_SCAN, 80);
            case "build_complete", "gametest_pass" -> setMood(Mood.PROUD, 80);
            case "cora_chat" -> setMood(Mood.CURIOUS, 60);
            default -> setMood(Mood.IDLE_SMILE, 40);
        }
    }

    public void setMood(Mood next, int durationTicks) {
        this.mood = next;
        this.moodTicksRemaining = Math.max(1, durationTicks);
    }

    public void switchForm(Form target) {
        this.form = target;
    }

    public void tick() {
        if (moodTicksRemaining > 0) {
            moodTicksRemaining--;
            if (moodTicksRemaining == 0 && mood != Mood.IDLE_SMILE) {
                mood = Mood.IDLE_SMILE;
            }
        }
    }

    public Form getForm() { return form; }
    public Mood getMood() { return mood; }
}
