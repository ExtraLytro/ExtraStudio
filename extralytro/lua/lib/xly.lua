-- xly: shared helpers for ExtraLytro's on-camera tools (Lua 5.1, F01 fw 1.0a208).
--
-- Bound to the firmware's rfi.* table; argument rules come from the decompiled
-- bindings in RfiLua.c (see LUA_API.md, "Exact signatures"). Several bindings
-- call RfiAssertFailed on a bad argument, which REBOOTS the camera, so every
-- call below checks its arguments first.
--
-- scripts/luapack.py inlines this file at the top of each tool, so the tools
-- need no require path on the camera.

local xly = {}

xly.LOG_PATH = nil          -- set by a tool; nil = print only

local function stamp()
  local ok, t = pcall(rfi.clock)
  if ok and type(t) == "number" then return string.format("%9.2f", t) end
  return "        ?"
end

function xly.log(fmt, ...)
  local line = stamp() .. " " .. string.format(fmt, ...)
  print(line)
  if xly.LOG_PATH then
    local f = io.open(xly.LOG_PATH, "a")
    if f then f:write(line, "\n"); f:close() end
  end
end

-- rfi.sleep(n) hands n+1 to the OS sleep, in ThreadX ticks of unknown rate.
-- Measure ticks per second once against rfi.clock() (uptime, seconds).
local TICKS_PER_S = nil

function xly.ticks_per_second()
  if TICKS_PER_S then return TICKS_PER_S end
  local probe = 20
  local t0 = rfi.clock()
  rfi.sleep(probe)
  local dt = rfi.clock() - t0
  if dt <= 0 then
    TICKS_PER_S = 100            -- ThreadX default; only if the clock didn't move
  else
    TICKS_PER_S = (probe + 1) / dt
  end
  return TICKS_PER_S
end

function xly.ticks(seconds)
  local n = math.floor(seconds * xly.ticks_per_second() + 0.5)
  if n < 1 then n = 1 end
  return n
end

function xly.sleep(seconds)
  if seconds > 0 then rfi.sleep(xly.ticks(seconds)) end
end

-- Buttons ---------------------------------------------------------------
local BTN = rfi.input.btn
xly.BTN = BTN
local masked = {}

-- Route a button to this script (the stock UI stops seeing it). Always pair
-- with xly.unmask_all(), which xly.run() calls on every exit path.
function xly.mask(id)
  assert(type(id) == "number" and id >= 1 and id <= 4, "bad button id")
  rfi.input.mask(id)
  masked[#masked + 1] = id
end

function xly.unmask_all()
  for i = #masked, 1, -1 do
    pcall(rfi.input.unmask, masked[i])
    masked[i] = nil
  end
end

-- Wait up to `seconds` for a press. Returns the button id, or nil on timeout.
-- rfi.input.wait(t) returns (button, 1) for a press, (button, 0) for a release,
-- and nothing on timeout.
function xly.wait_press(seconds)
  local deadline = rfi.clock() + seconds
  while true do
    local left = deadline - rfi.clock()
    if left <= 0 then return nil end
    local b, pressed = rfi.input.wait(xly.ticks(left))
    if b and pressed == 1 then return b end
  end
end

-- Battery: rfi.bat() -> "volts,current,charge%,temp,...". nil if unreadable.
function xly.battery_percent()
  local ok, s = pcall(rfi.bat)
  if not ok or type(s) ~= "string" then return nil end
  local _, _, pct = string.find(s, "^[^,]*,[^,]*,%s*([%d%.]+)")
  return pct and tonumber(pct) or nil
end

-- Capture ---------------------------------------------------------------
-- rfi.monitor() only queues a console command and returns at once, so wait on
-- the capture pipeline: first for the shot to show up as pending, then for
-- the pending count to drain back to what it was.
function xly.capture(timeout)
  timeout = timeout or 20
  local before = rfi.capture.getPending()
  rfi.monitor("rficapture")
  local t0 = rfi.clock()
  local seen = false
  while rfi.clock() - t0 < timeout do
    local n = rfi.capture.getPending()
    if n > before then seen = true end
    if seen and n <= before then return true end
    if not seen and rfi.clock() - t0 > 3 then
      -- Too quick to catch as pending: treat a settled pipeline as done.
      if n <= before then return true end
    end
    xly.sleep(0.1)
  end
  return false
end

-- Lens ------------------------------------------------------------------
-- focus()/zoom() with no argument read the motor position (integer); with one
-- number they move there, wait up to 3 s, and return the reached position.
-- Anything else asserts, so check here.
function xly.focus(pos)
  if pos == nil then return rfi.lens.focus() end
  assert(type(pos) == "number", "focus position must be a number")
  return rfi.lens.focus(math.floor(pos + 0.5))
end

function xly.zoom(pos)
  if pos == nil then return rfi.lens.zoom() end
  assert(type(pos) == "number", "zoom position must be a number")
  return rfi.lens.zoom(math.floor(pos + 0.5))
end

-- Capture flags: calibration/darkframe/saveraw(bool) set a flag, () reads it.
function xly.flag(name, value)
  local f = assert(rfi.capture[name], "no capture flag " .. tostring(name))
  if value == nil then return f() end
  assert(type(value) == "boolean", "capture flag must be true/false")
  return f(value)
end

-- Merge XLY_CONFIG (written by luapack.py) over a tool's defaults. A value
-- must have the same type as its default; unknown keys are an error.
-- Every tool also takes `usb` (bool): set by luatools.deploy when the camera is
-- on USB, where the lens is unpowered and the shutter ignored until the
-- viewfinder is up (`rfiusb 0`); xly.run then switches back with `rfiusb 1`.
xly.USB = false

function xly.config(defaults)
  local c = {}
  if defaults.usb == nil then defaults.usb = false end
  for k, v in pairs(defaults) do c[k] = v end
  for k, v in pairs(XLY_CONFIG or {}) do
    if defaults[k] == nil then error("unknown setting " .. tostring(k)) end
    if type(v) ~= type(defaults[k]) then
      error(string.format("setting %s must be a %s", k, type(defaults[k])))
    end
    c[k] = v
  end
  -- Launch arguments override the packed settings: `rfilua2 <path> k=v k=v`
  -- makes the firmware run `rfi.argstr = "<path> k=v k=v"` before the script
  -- (RfiLua.c FUN_8067be74, decompiled 2026-12-09), so a phone can set a
  -- tool's settings at launch without uploading anything.
  if type(rfi.argstr) == "string" then
    local first = true
    for tok in string.gmatch(rfi.argstr, "%S+") do
      if first then
        first = false                 -- the script path
      else
        local _, _, k, v = string.find(tok, "^([%a_][%w_]*)=(.*)$")
        if not k then error("bad launch argument " .. tok) end
        local d = defaults[k]
        if d == nil then error("unknown setting " .. k) end
        if type(d) == "number" then
          local n = tonumber(v)
          if not n then error(string.format("setting %s must be a number", k)) end
          c[k] = n
        elseif type(d) == "boolean" then
          if v ~= "true" and v ~= "false" then
            error(string.format("setting %s must be true or false", k))
          end
          c[k] = (v == "true")
        else
          c[k] = v
        end
      end
    end
  end
  xly.USB = c.usb
  return c
end

-- Run a tool body with guaranteed cleanup. `cleanup` runs on success, error
-- and abort; buttons are always unmasked.
function xly.run(name, body, cleanup)
  xly.log("%s: start%s", name, xly.USB and " (USB: viewfinder on)" or "")
  local ok, err = pcall(function()
    if xly.USB then
      rfi.monitor("rfiusb 0")
      xly.sleep(3)                 -- the viewfinder needs ~3 s before the lens is powered
    end
    body()
  end)
  if not ok then xly.log("%s: ERROR %s", name, tostring(err)) end
  if cleanup then
    local cok, cerr = pcall(cleanup)
    if not cok then xly.log("%s: cleanup error %s", name, tostring(cerr)) end
  end
  xly.unmask_all()
  if xly.USB then pcall(rfi.monitor, "rfiusb 1") end
  xly.log("%s: %s", name, ok and "done" or "stopped")
  return ok
end

return xly
