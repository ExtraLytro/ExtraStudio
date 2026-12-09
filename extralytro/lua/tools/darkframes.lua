-- Dark frames: `count` captures with the camera's dark-frame flag on, at the
-- current exposure, for noise maps / master darks on the PC. The flag is put
-- back to what it was afterwards.
--
-- The flag is the one `rfidarkframe N` sets (a RAM-only RfiCapture field).
-- With it set, SdiModeStill powers the lens driver off for the exposure, so the
-- mechanical shutter stays shut: NO LENS CAP NEEDED, and the .TXT says
-- "darkFrame": true. Verified on the F01 by ExtraStudio 2026-12-07 (scene
-- correlation 0.03 with the lens uncovered). See ExtraStudio's
-- extralytro/darkframe.py for how the frames are used in decode.

local C = xly.config({
  count = 3,          -- 1..64
  delay = 0,          -- seconds before the first frame
  log = "i:/lua/darkframes.log",
})

assert(C.count >= 1 and C.count <= 64, "count must be 1..64")
assert(C.delay >= 0, "delay must be >= 0")
xly.LOG_PATH = C.log ~= "" and C.log or nil

local before = nil

xly.run("darkframes", function()
  before = xly.flag("darkframe")
  xly.log("dark-frame flag was %s; %d frames", tostring(before), C.count)
  xly.sleep(C.delay)
  xly.flag("darkframe", true)
  for i = 1, C.count do
    local ok = xly.capture()
    xly.log("dark frame %d/%d %s", i, C.count, ok and "" or "(timed out)")
  end
end, function()
  if before ~= nil then
    xly.flag("darkframe", before)
    xly.log("dark-frame flag restored to %s", tostring(before))
  end
end)
