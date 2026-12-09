-- Mock of the F01 firmware's rfi.* table for offline tests (Lua 5.1).
-- Argument rules follow the decompiled RfiLua.c bindings: where the firmware
-- calls RfiAssertFailed (camera reboots) this raises "ASSERT: ...", where it
-- calls lua_error this raises a normal error. Time is simulated.

MOCK = {
  t = 100.0,             -- uptime seconds (rfi.clock)
  tps = 100,             -- ThreadX ticks per second behind rfi.sleep / input.wait
  focus = 1200, zoom = 40,
  flags = { saveraw = true, darkframe = false, calibration = false },
  pending = {},          -- completion times of queued captures
  shots = {},            -- {t=, focus=, darkframe=}
  monitor = {},          -- commands passed to rfi.monitor
  events = {},           -- scripted {t=, btn=, act=} (act 0 press, 1 release)
  masked = {},           -- button id -> mask count
  battery = 80,
  capture_time = 0.6,
  fail_capture_at = nil, -- shot number whose capture raises
}

local function boom(msg) error("ASSERT: " .. msg, 2) end
local function advance(dt) MOCK.t = MOCK.t + dt end
local function isnum(v) return type(v) == "number" end

rfi = {}
function rfi.clock() return MOCK.t end
function rfi.sleep(n)
  if select("#", n) ~= 1 or not isnum(n) then error("lua_gettop(L) == 1") end
  advance((n + 1) / MOCK.tps)
end
function rfi.rtc() return 2026, 12, 9 end
function rfi.bat() return string.format("3.95,-0.598,%d,39.68,0,%d", MOCK.battery, MOCK.t) end
function rfi.scripts(user) return user and "i:/lua/" or "a:/lua/" end

function rfi.monitor(...)
  if select("#", ...) ~= 1 then error("lua_gettop(L) == 1") end
  local cmd = ...
  if type(cmd) ~= "string" then error("lua_isstring(L, 1)") end
  MOCK.monitor[#MOCK.monitor + 1] = cmd
  if cmd == "rficapture" then
    local n = #MOCK.shots + 1
    if MOCK.fail_capture_at == n then error("mock capture failure") end
    MOCK.shots[n] = { t = MOCK.t, focus = MOCK.focus, darkframe = MOCK.flags.darkframe }
    MOCK.pending[#MOCK.pending + 1] = MOCK.t + MOCK.capture_time
  end
end

-- input
rfi.input = { btn = { POWER = 1, PLAY = 2, MENU = 3, SHUTTER = 4 },
              act = { PRESS = 0, RELEASE = 1 } }
function rfi.input.mask(...)
  if select("#", ...) < 1 then error("lua_gettop(L) >= 1") end
  for i = 1, select("#", ...) do
    local id = select(i, ...)
    if not isnum(id) then error("lua_isnumber(L, i)") end
    if id <= 0 or id >= 5 then error("inputId > 0 && inputId < (int)_RfiLuaInputInvalid") end
    MOCK.masked[id] = (MOCK.masked[id] or 0) + 1
  end
end
function rfi.input.unmask(...)
  for i = 1, select("#", ...) do
    local id = select(i, ...)
    if not isnum(id) then error("lua_isnumber(L, i)") end
    MOCK.masked[id] = (MOCK.masked[id] or 0) - 1
  end
end
function rfi.input.clear() end
function rfi.input.wait(...)
  local n = select("#", ...)
  if n > 1 then error("lua_gettop(L) == 0 || lua_gettop(L) == 1") end
  local ticks = ...
  if n == 1 and not isnum(ticks) then error("lua_isnumber(L, 1)") end
  local deadline = MOCK.t + (n == 1 and ticks / MOCK.tps or 1e9)
  for i, e in ipairs(MOCK.events) do
    if e.t <= deadline and (MOCK.masked[e.btn] or 0) > 0 then
      table.remove(MOCK.events, i)
      if e.t > MOCK.t then MOCK.t = e.t end
      return e.btn, (e.act ~= 1) and 1 or 0
    end
  end
  MOCK.t = deadline
end

-- capture
local function pending_count()
  local keep = {}
  for _, done in ipairs(MOCK.pending) do
    if done > MOCK.t then keep[#keep + 1] = done end
  end
  MOCK.pending = keep
  return #keep
end
local function flag_binding(name)
  return function(...)
    local n = select("#", ...)
    if n ~= 0 then
      if n ~= 1 or type((...)) ~= "boolean" then
        boom("Invalid parameters to lua.capture." .. name .. "()")
      end
      MOCK.flags[name] = (...)
    end
    return MOCK.flags[name]
  end
end
rfi.capture = {
  saveraw = flag_binding("saveraw"),
  darkframe = flag_binding("darkframe"),
  calibration = flag_binding("calibration"),
  getPending = function(...)
    if select("#", ...) ~= 0 then error("lua_gettop(L) == 0") end
    return pending_count()
  end,
}

-- lens
local function motor(name)
  return function(...)
    local n = select("#", ...)
    if n == 0 then return MOCK[name] end
    local v = ...
    if n ~= 1 or not isnum(v) then boom("Invalid parameters to lua.lens." .. name .. "()") end
    MOCK[name] = math.floor(v)           -- lua_tointeger truncates
    advance(0.2)
    return MOCK[name]
  end
end
rfi.lens = {
  focus = motor("focus"),
  zoom = motor("zoom"),
  info = function(...)
    if select("#", ...) ~= 0 then error("lua_gettop(L) == 0") end
    return 7.14, 1.93, -7041.85, 1.11
  end,
  offset = function() boom("rfi.lens.offset must never be called in tests") end,
}

rfi.main = { mlacalibrated = function() return true end }
rfi.settings = {}
rfi.file = {}
rfi.uart = {}
rfi.inspect = {}
