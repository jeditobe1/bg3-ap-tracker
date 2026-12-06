-- Lock pins (see tools/gate_pins.py).
--
-- A lock pin's popup hosts the gate item it waits on, and a hosted item is
-- only "have / don't have". The Moonlight Towers gate is one progressive
-- counter whose tiers open different doors, so tiers 2 and 3 host these helper
-- toggles instead, kept here in step with the counter. Hiding a lock pin does
-- not depend on them: the pins hide on the counter itself.

local MOONLIGHT = "gate_progressive_moonlight_towers"
local TIERS = { gate_moonlight_tier2 = 2, gate_moonlight_tier3 = 3 }

local function sync_moonlight_tiers()
    local counter = Tracker:FindObjectForCode(MOONLIGHT)
    local n = counter and counter.AcquiredCount or 0
    for code, tier in pairs(TIERS) do
        local helper = Tracker:FindObjectForCode(code)
        if helper then
            local want = n >= tier
            if helper.Active ~= want then helper.Active = want end
        end
    end
end

if ScriptHost.AddWatchForCode then
    ScriptHost:AddWatchForCode("bg3_lock_moonlight_tiers", MOONLIGHT, sync_moonlight_tiers)
end
sync_moonlight_tiers()
