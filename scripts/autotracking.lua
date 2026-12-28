-- BG3 AP autotracker (hand-authored)
-- Reads globals defined by scripts/autotracking_generated.lua:
--   AP_ITEM_ID_TO_CODE        (id -> toggle code)
--   AP_LOCATION_ID_TO_SECTION (id -> "@Region/Location/Location" code)
--   REGION_SECTION_CODES      (array of all section codes)

-- Visibility is driven by the Goal / Killsanity / Questsanity items (see
-- items.json + locations.json visibility_rules). on_clear sets those from
-- slot_data so AP-connected behavior matches what the server's pool implies;
-- in non-AP mode the user clicks the same items to filter manually.

SLOT_DATA = {}

local DISTINCT_CONSUMABLE_CODES = {
    "level_fragment", "stat_boost", "filler", "trap",
    "equipment_pre_halsin", "equipment_act1", "equipment_act2", "equipment_act3",
    "gate_progressive_moonlight_towers",
}

local function code_for_item(item_id)
    if AP_ITEM_ID_TO_CODE[item_id] then return AP_ITEM_ID_TO_CODE[item_id], "toggle" end
    if item_id == 1 then return "level_fragment", "consumable" end
    if item_id >= 5 and item_id <= 34 then return "stat_boost", "consumable" end
    -- Region-locking Progressive Moonlight Towers (apworld v0.6.0+, AP id
    -- 114). Receivable up to 3 times (5 before apworld v0.7.1): 1 unlocks
    -- Moonrise Towers, 2 the rooftop, 3 the
    -- Mindflayer Colony. Single-receive gates 100..113 are routed via
    -- AP_ITEM_ID_TO_CODE; 114 is the only counter and lands here.
    if item_id == 114 then return "gate_progressive_moonlight_towers", "consumable" end
    if item_id >= 1000 and item_id < 5000 then
        -- Equipment: routed to per-act-gate counter via the generated table.
        local code = AP_EQUIPMENT_ID_TO_ACT_GATE_CODE and AP_EQUIPMENT_ID_TO_ACT_GATE_CODE[item_id]
        if code then return code, "consumable" end
        return nil, nil
    end
    if item_id >= 5000 and item_id < 7000 then return "filler", "consumable" end
    if item_id >= 7000 and item_id < 8000 then return "trap", "consumable" end
    return nil, nil
end

local function reset_all_items()
    for _, code in pairs(AP_ITEM_ID_TO_CODE) do
        local o = Tracker:FindObjectForCode(code)
        if o then o.Active = false end
    end
    for _, code in ipairs(DISTINCT_CONSUMABLE_CODES) do
        local o = Tracker:FindObjectForCode(code)
        if o then o.AcquiredCount = 0 end
    end
    if AP_UDF_LOCATION_ID_TO_TOGGLE then
        for _, code in pairs(AP_UDF_LOCATION_ID_TO_TOGGLE) do
            local o = Tracker:FindObjectForCode(code)
            if o then o.Active = false end
        end
    end
end

-- Goal stage codes from items.json Goal progressive (matches the values in
-- apworld options.py: 0=Halsin, 1=Wwargaz, 2=Act1UDF, 3=Myrkul, 4=Act2UDF).
local GOAL_HALSIN, GOAL_WWARGAZ, GOAL_ACT1_UDF, GOAL_MYRKUL, GOAL_ACT2_UDF = 0, 1, 2, 3, 4
-- apworld v0.7.0 added the Act 3 goals. Their Act 3 regions are out of scope
-- for this pack, but a player on one of these goals still plays Acts 1-2, so
-- the goals must resolve to a valid Goal stage and gate pool.
local GOAL_NETHERBRAIN, GOAL_ACT3_UDF = 5, 6

-- Region-locking gate items (apworld v0.6.0+). When BlockEntrances is on,
-- the items in this player's pool depend on goal -- the rest are auto-enabled
-- so access_rules referencing them still pass. Mirrors items.py:159-181.
local ALL_GATE_TOGGLES = {
    "gate_nautiloid_control_panel", "gate_withers_crypt",
    "gate_blighted_village_well", "gate_goblin_camp",
    "gate_underdark", "gate_hags_fireplace", "gate_zhentarim_basement",
    "gate_grymforge", "gate_mountain_pass", "gate_creche",
    "gate_act2", "gate_last_light_basement", "gate_reithwins_masons_guild",
    "gate_shar_trials", "gate_act3",
    -- Act 3 region gates (apworld v0.8.0).
    "gate_lower_city_east", "gate_lower_city_sewers", "gate_elfsong_basement", "gate_sorcerous_sundries",
    "gate_house_of_hope", "gate_murder_tribunal", "gate_blushing_mermaid", "gate_cazadors_palace",
    "gate_counting_house", "gate_steel_watch_foundry", "gate_house_of_grief", "gate_undercity_ruins",
    "gate_ancient_lair", "gate_endgame",
}
local ALL_GATE_COUNTERS = { "gate_progressive_moonlight_towers" }

local function pool_gates_for_goal(goal)
    -- Return the set of gate codes that ARE in the player's pool for this
    -- goal when BlockEntrances is on. Codes outside this set get
    -- auto-enabled so they don't block access_rules pointlessly.
    -- apworld v0.7.0 promoted Hag's Fireplace and Zhentarim Basement out of
    -- the non-Halsin branch (items.py) -- they are now placed for every goal.
    local pool = {
        gate_nautiloid_control_panel = true,
        gate_withers_crypt = true,
        gate_goblin_camp = true,
        gate_hags_fireplace = true,
        gate_zhentarim_basement = true,
    }
    if goal == GOAL_HALSIN then
        pool.gate_blighted_village_well = true
    else
        pool.gate_underdark = true
        pool.gate_grymforge = true
        pool.gate_mountain_pass = true
        pool.gate_creche = true
        if goal ~= GOAL_WWARGAZ and goal ~= GOAL_ACT1_UDF then
            pool.gate_act2 = true
            pool.gate_last_light_basement = true
            pool.gate_reithwins_masons_guild = true
            pool.gate_shar_trials = true
            pool.gate_progressive_moonlight_towers = true  -- counter, max 3
            if goal ~= GOAL_MYRKUL and goal ~= GOAL_ACT2_UDF then
                pool.gate_act3 = true
                -- apworld v0.8.0: the Act 3 region gates join the pool on the
                -- same goals as the Act 3 gate itself.
                pool.gate_lower_city_east = true
                pool.gate_lower_city_sewers = true
                pool.gate_elfsong_basement = true
                pool.gate_sorcerous_sundries = true
                pool.gate_house_of_hope = true
                pool.gate_murder_tribunal = true
                pool.gate_blushing_mermaid = true
                pool.gate_cazadors_palace = true
                pool.gate_counting_house = true
                pool.gate_steel_watch_foundry = true
                pool.gate_house_of_grief = true
                pool.gate_undercity_ruins = true
                pool.gate_ancient_lair = true
                pool.gate_endgame = true
            end
        end
    end
    return pool
end

local function apply_gate_auto_enable()
    -- When BlockEntrances is off, every gate is "given" so access_rules
    -- referencing them pass trivially. When BlockEntrances is on, gates
    -- outside the player's goal-pool get the same treatment (they'd never
    -- arrive otherwise). Gates inside the pool are left to natural item
    -- receipt via on_item.
    --
    -- Known cosmetic: out-of-pool gates render the same as in-pool received
    -- ones (bright icon, no badge). Attempts to mark them differently via
    -- .IconMods or :SetOverlay didn't render in PopTracker; left as-is for
    -- now so the lua stays simple. Pin coloring stays correct because
    -- access_rules see the gate as supplied either way.
    local block_on = (SLOT_DATA.block_entrances or 0) ~= 0
    local goal = SLOT_DATA.goal or 0
    local pool = block_on and pool_gates_for_goal(goal) or {}
    for _, code in ipairs(ALL_GATE_TOGGLES) do
        local t = Tracker:FindObjectForCode(code)
        if t and not pool[code] then t.Active = true end
    end
    for _, code in ipairs(ALL_GATE_COUNTERS) do
        local c = Tracker:FindObjectForCode(code)
        if c and not pool[code] then c.AcquiredCount = 3 end
    end
end

local function apply_status_badges()
    local goal_item = Tracker:FindObjectForCode("goal")
    if goal_item and SLOT_DATA.goal ~= nil then
        goal_item.CurrentStage = SLOT_DATA.goal
    end
    local ks = Tracker:FindObjectForCode("killsanity")
    if ks then ks.Active = (SLOT_DATA.killsanity or 0) ~= 0 end
    local qs = Tracker:FindObjectForCode("questsanity")
    if qs then qs.Active = (SLOT_DATA.questsanity or 0) ~= 0 end
    -- Containersanity creates locations only at its top option value (2,
    -- "i_suppose_if_you_insist"); value 1 creates none.
    local cs = Tracker:FindObjectForCode("containersanity")
    if cs then cs.Active = (SLOT_DATA.containersanity or 0) == 2 end
    local be = Tracker:FindObjectForCode("block_entrances")
    if be then be.Active = (SLOT_DATA.block_entrances or 0) ~= 0 end
    apply_gate_auto_enable()
end

-- Overworld count lines ("Chests & bags 120"): each folds several checks, so
-- it is counted down once per check. AGGREGATE_COUNTED makes that idempotent,
-- since PopTracker replays every checked location after connecting.
local AGGREGATE_COUNTED = {}

local function reset_aggregates()
    AGGREGATE_COUNTED = {}
    if not AP_LOCATION_ID_TO_AGGREGATE then return end
    local done = {}
    for _, code in pairs(AP_LOCATION_ID_TO_AGGREGATE) do
        if not done[code] then
            done[code] = true
            local s = Tracker:FindObjectForCode(code)
            if s then s.AvailableChestCount = s.ChestCount end
        end
    end
end

local function count_aggregate(location_id)
    local code = AP_LOCATION_ID_TO_AGGREGATE and AP_LOCATION_ID_TO_AGGREGATE[location_id]
    if not code or AGGREGATE_COUNTED[location_id] then return end
    AGGREGATE_COUNTED[location_id] = true
    local s = Tracker:FindObjectForCode(code)
    if s and s.AvailableChestCount > 0 then
        s.AvailableChestCount = s.AvailableChestCount - 1
    end
end

local function reconcile_sections()
    -- Reset every known section to uncleared, then mark checked ones cleared.
    -- Visibility filtering happens declaratively via visibility_rules
    -- referencing the goal/killsanity/questsanity items.
    reset_aggregates()
    local checked = {}
    if Archipelago.CheckedLocations then
        for _, lid in ipairs(Archipelago.CheckedLocations) do checked[lid] = true end
    end
    local cleared_count = 0
    for lid, section_code in pairs(AP_LOCATION_ID_TO_SECTION) do
        local s = Tracker:FindObjectForCode(section_code)
        if s then
            if checked[lid] then
                s.AvailableChestCount = 0
                count_aggregate(lid)
                cleared_count = cleared_count + 1
            else
                s.AvailableChestCount = s.ChestCount
            end
        end
    end
    -- Mirror UDF progress on the items-grid toggle row.
    if AP_UDF_LOCATION_ID_TO_TOGGLE then
        for lid, code in pairs(AP_UDF_LOCATION_ID_TO_TOGGLE) do
            local t = Tracker:FindObjectForCode(code)
            if t then t.Active = checked[lid] == true end
        end
    end
    return cleared_count
end

local function mark_location_cleared(location_id)
    local section_code = AP_LOCATION_ID_TO_SECTION[location_id]
    if section_code then
        local s = Tracker:FindObjectForCode(section_code)
        if s then s.AvailableChestCount = 0 end
    end
    count_aggregate(location_id)
    -- Goal-progress toggle: if this AP location corresponds to one of the
    -- 16 User Defined Fights (or the Halsin rescue), flip its toggle on so
    -- the items-grid row shows progression. AP_UDF_LOCATION_ID_TO_TOGGLE is
    -- emitted by the generator from UserDefinedFights.valid_keys plus a
    -- hardcoded entry for the Halsin rescue (id 114 -> udf_rescue_halsin).
    local udf_code = AP_UDF_LOCATION_ID_TO_TOGGLE and AP_UDF_LOCATION_ID_TO_TOGGLE[location_id]
    if udf_code then
        local t = Tracker:FindObjectForCode(udf_code)
        if t then t.Active = true end
    end
end

-- "Follow Player Location": when the opt_follow_tab toggle is on, switch the
-- active tab to the region of the most recent *live* check. Region name is the
-- segment of the section code between "@" and the first "/", which matches the
-- layout tab titles ("@Druid Grove/..." -> tab "Druid Grove").
--
-- On connect, PopTracker replays every already-checked location through the
-- location handler. We suppress tab-following for a short settle window after
-- on_clear so that backlog doesn't yank the UI to whatever check happens to be
-- last. Live checks (made while playing) arrive well after the window closes.
local TAB_FOLLOW_SETTLE = 0  -- seconds remaining during which checks won't switch tabs

local function follow_tab_to_location(location_id)
    if TAB_FOLLOW_SETTLE > 0 then return end
    -- A two-stage progressive (on / off) so one click flips it; its "on"
    -- stage is the one that provides the code.
    if Tracker:ProviderCountForCode("opt_follow_tab") == 0 then return end
    local section_code = AP_LOCATION_ID_TO_SECTION[location_id]
    if not section_code then return end
    local region = section_code:match("^@([^/]+)/")
    if not region then return end
    -- Region tabs are nested inside per-act tabs; activate the act first so the
    -- region's tab group is the visible one, then the region itself. Each tab
    -- widget ignores names it doesn't own, so sending both is safe.
    local act = AP_REGION_TO_ACT_TAB and AP_REGION_TO_ACT_TAB[region]
    if act then Tracker:UiHint("ActivateTab", act) end
    -- The area's tab; when it has sub-tabs, its first one shares the area's
    -- title, so this also brings the main map forward.
    Tracker:UiHint("ActivateTab", region)
    -- A check pinned on another area's map (it keeps its own region's rules,
    -- so it is listed under that region): open that area.
    local host = AP_LOCATION_ID_TO_HOST_TAB and AP_LOCATION_ID_TO_HOST_TAB[location_id]
    if host then
        local host_act = AP_REGION_TO_ACT_TAB and AP_REGION_TO_ACT_TAB[host]
        if host_act then Tracker:UiHint("ActivateTab", host_act) end
        Tracker:UiHint("ActivateTab", host)
    end
    -- A check pinned on a sub-tab's map (e.g. "Blighted Village Interiors")
    -- opens that sub-tab instead. Sub-tab titles are unique in the layout.
    local sub = AP_LOCATION_ID_TO_SUBTAB and AP_LOCATION_ID_TO_SUBTAB[location_id]
    if sub then Tracker:UiHint("ActivateTab", sub) end
end

-- Hint highlighting: a hinted check in this world glows on its map pin and
-- list entry, coloured by the hint's status (priority, unspecified, no
-- priority, avoid). The server keeps this slot's hints in data storage under
-- "_read_hints_<team>_<slot>". Section.Highlight needs PopTracker 0.32+;
-- older versions skip all of this.
local HINT_STATUS_TO_HIGHLIGHT = {}
if Highlight then
    HINT_STATUS_TO_HIGHLIGHT = {
        [0]  = Highlight.Unspecified,
        [10] = Highlight.NoPriority,
        [20] = Highlight.Avoid,
        [30] = Highlight.Priority,
        [40] = Highlight.None,  -- found
    }
end
-- When one count line folds several hinted checks, the strongest wins.
local HIGHLIGHT_RANK = {}
if Highlight then
    HIGHLIGHT_RANK = {
        [Highlight.None] = 0, [Highlight.Avoid] = 1, [Highlight.NoPriority] = 2,
        [Highlight.Unspecified] = 3, [Highlight.Priority] = 4,
    }
end
local HINT_HIGHLIGHT = {}  -- location id -> Highlight value, from the last hint list
local HIGHLIGHTED = {}     -- section codes we have set, so a refresh can reset them

local function hints_key()
    return string.format("_read_hints_%s_%s",
        tostring(Archipelago.TeamNumber), tostring(Archipelago.PlayerNumber))
end

local function set_highlight(code, value)
    local s = Tracker:FindObjectForCode(code)
    if s and s.Highlight ~= nil then
        s.Highlight = value
        HIGHLIGHTED[code] = true
    end
end

local function apply_hint_highlights()
    if not Highlight then return end
    for code in pairs(HIGHLIGHTED) do
        local s = Tracker:FindObjectForCode(code)
        if s then s.Highlight = Highlight.None end
    end
    HIGHLIGHTED = {}
    local checked = {}
    if Archipelago.CheckedLocations then
        for _, lid in ipairs(Archipelago.CheckedLocations) do checked[lid] = true end
    end
    local aggregate_best = {}
    for lid, hl in pairs(HINT_HIGHLIGHT) do
        if not checked[lid] and hl ~= Highlight.None then
            local code = AP_LOCATION_ID_TO_SECTION[lid]
            if code then set_highlight(code, hl) end
            local agg = AP_LOCATION_ID_TO_AGGREGATE and AP_LOCATION_ID_TO_AGGREGATE[lid]
            if agg then
                local cur = aggregate_best[agg]
                if not cur or HIGHLIGHT_RANK[hl] > HIGHLIGHT_RANK[cur] then
                    aggregate_best[agg] = hl
                end
            end
        end
    end
    for agg, hl in pairs(aggregate_best) do set_highlight(agg, hl) end
end

local function on_hints(key, hints)
    if key ~= hints_key() or not Highlight then return end
    HINT_HIGHLIGHT = {}
    for _, hint in ipairs(hints or {}) do
        -- Only hints whose location is in this world (we are the finder).
        if hint.finding_player == Archipelago.PlayerNumber then
            local hl = HINT_STATUS_TO_HIGHLIGHT[hint.status]
            if hl == nil then
                -- Servers older than hint status only send "found".
                hl = hint.found and Highlight.None or Highlight.Unspecified
            end
            HINT_HIGHLIGHT[hint.location] = hl
        end
    end
    apply_hint_highlights()
end

local function on_clear_inner(slot_data)
    SLOT_DATA = slot_data or {}
    reset_all_items()
    local cleared = reconcile_sections()
    apply_status_badges()
    HINT_HIGHLIGHT = {}
    apply_hint_highlights()
    if Highlight and Archipelago.PlayerNumber and Archipelago.PlayerNumber > 0 then
        Archipelago:SetNotify({hints_key()})
        Archipelago:Get({hints_key()})
    end
    -- Suppress tab-following while the connect backlog replays. If frame handlers
    -- aren't available (older PopTracker), leave it at 0 so the feature still works.
    if ScriptHost.AddOnFrameHandler then TAB_FOLLOW_SETTLE = 2.0 end
    print(string.format("BG3 AP: connected. %d locations already cleared. goal=%s ks=%s qs=%s be=%s cs=%s",
        cleared,
        tostring(SLOT_DATA.goal), tostring(SLOT_DATA.killsanity), tostring(SLOT_DATA.questsanity),
        tostring(SLOT_DATA.block_entrances), tostring(SLOT_DATA.containersanity)))
end

local function on_clear(slot_data)
    -- BulkUpdate defers map redraws. If anything below raised and left it on,
    -- the maps would stop responding to every later item change (including
    -- the Display toggles), so it is always switched back off.
    Tracker.BulkUpdate = true
    local ok, err = pcall(on_clear_inner, slot_data)
    Tracker.BulkUpdate = false
    if not ok then print("BG3 AP: error while syncing on connect: " .. tostring(err)) end
end

local function on_item(index, item_id, item_name, player_number)
    local code, kind = code_for_item(item_id)
    if not code then
        print(string.format("BG3 AP: unhandled item id=%s name=%s", tostring(item_id), tostring(item_name)))
        return
    end
    local o = Tracker:FindObjectForCode(code)
    if not o then return end
    if kind == "toggle" then
        o.Active = true
    else
        o.AcquiredCount = (o.AcquiredCount or 0) + 1
    end
end

local function on_location(location_id, location_name)
    mark_location_cleared(location_id)
    follow_tab_to_location(location_id)
    -- A checked location stops glowing (and its count line drops it).
    if HINT_HIGHLIGHT[location_id] ~= nil and Highlight then
        HINT_HIGHLIGHT[location_id] = Highlight.None
        apply_hint_highlights()
    end
end

-- Locking: when AP is connected the slot's goal/killsanity/questsanity are
-- authoritative. If the user clicks one of the settings items, revert it to
-- the slot_data value. In non-AP mode the watch is a no-op so users can still
-- configure manually.
local LOCK_RESYNCING = false

local function lock_setting_if_ap(code)
    if LOCK_RESYNCING then return end
    if Archipelago.PlayerNumber and Archipelago.PlayerNumber > 0 then
        LOCK_RESYNCING = true
        apply_status_badges()
        LOCK_RESYNCING = false
    end
end

Archipelago:AddClearHandler("bg3_clear", on_clear)
Archipelago:AddItemHandler("bg3_items", on_item)
Archipelago:AddLocationHandler("bg3_loc", on_location)
Archipelago:AddRetrievedHandler("bg3_hints_get", on_hints)
Archipelago:AddSetReplyHandler("bg3_hints_set", on_hints)
ScriptHost:AddWatchForCode("bg3_lock_goal",             "goal",             lock_setting_if_ap)
ScriptHost:AddWatchForCode("bg3_lock_killsanity",       "killsanity",       lock_setting_if_ap)
ScriptHost:AddWatchForCode("bg3_lock_questsanity",      "questsanity",      lock_setting_if_ap)
ScriptHost:AddWatchForCode("bg3_lock_containersanity",  "containersanity",  lock_setting_if_ap)
ScriptHost:AddWatchForCode("bg3_lock_block_entrances",  "block_entrances",  lock_setting_if_ap)
if ScriptHost.AddOnFrameHandler then
    ScriptHost:AddOnFrameHandler("bg3_tab_settle", function(elapsed)
        if TAB_FOLLOW_SETTLE > 0 then TAB_FOLLOW_SETTLE = TAB_FOLLOW_SETTLE - elapsed end
    end)
end

print("BG3 AP autotracker loaded")
