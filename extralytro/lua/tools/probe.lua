-- Probe: read-only. Prints what the tools rely on, so a first run on the
-- camera checks the bindings without moving the lens or taking a picture.

local C = xly.config({
  log = "i:/lua/probe.log",
})
xly.LOG_PATH = C.log ~= "" and C.log or nil

xly.run("probe", function()
  xly.log("lua %s", _VERSION)
  xly.log("ticks/s %.1f", xly.ticks_per_second())
  local y, m, d = rfi.rtc()
  xly.log("rtc %s-%s-%s", tostring(y), tostring(m), tostring(d))
  xly.log("battery %s%% (raw %s)", tostring(xly.battery_percent()), tostring(rfi.bat()))
  local f, n, fp, zp = rfi.lens.info()
  xly.log("lens info focal %s f/%s focus %s zoom %s",
          tostring(f), tostring(n), tostring(fp), tostring(zp))
  xly.log("focus motor %s zoom motor %s", tostring(xly.focus()), tostring(xly.zoom()))
  for _, k in ipairs({ "saveraw", "darkframe", "calibration" }) do
    xly.log("flag %s = %s", k, tostring(xly.flag(k)))
  end
  xly.log("pending captures %s", tostring(rfi.capture.getPending()))
  xly.log("mla calibrated %s", tostring(rfi.main.mlacalibrated()))
end)
