-- Intervalometer / time-lapse: one shot every `interval` seconds, `count` times.
-- MENU stops it. Stops early when the battery is at or below `min_battery` %.
-- Exposure is whatever the camera is set to (auto, or Studio's manual mode).

local C = xly.config({
  interval = 10,      -- seconds between shot starts (>= 2)
  count = 10,         -- number of shots (1..2000)
  delay = 0,          -- seconds to wait before the first shot
  min_battery = 15,   -- stop at or below this charge (%)
  log = "i:/lua/intervalometer.log",
})

assert(C.interval >= 2, "interval must be at least 2 s")
assert(C.count >= 1 and C.count <= 2000, "count must be 1..2000")
assert(C.delay >= 0, "delay must be >= 0")
xly.LOG_PATH = C.log ~= "" and C.log or nil

local taken, failed = 0, 0

xly.run("intervalometer", function()
  xly.mask(xly.BTN.MENU)
  xly.log("interval %.1fs, count %d, delay %.1fs (MENU stops)", C.interval, C.count, C.delay)
  if C.delay > 0 and xly.wait_press(C.delay) == xly.BTN.MENU then
    xly.log("stopped by MENU before the first shot"); return
  end
  for i = 1, C.count do
    local t0 = rfi.clock()
    local pct = xly.battery_percent()
    if pct and pct <= C.min_battery then
      xly.log("battery %d%% <= %d%%: stopping", pct, C.min_battery); return
    end
    if xly.capture() then taken = taken + 1 else failed = failed + 1 end
    xly.log("shot %d/%d %s", i, C.count, failed > 0 and "(some timed out)" or "")
    if i < C.count then
      local left = C.interval - (rfi.clock() - t0)
      if left > 0 and xly.wait_press(left) == xly.BTN.MENU then
        xly.log("stopped by MENU"); return
      end
    end
  end
end)

xly.log("taken %d, timed out %d", taken, failed)
