-- Focus bracket: one shot at each focus-motor position, then focus goes back
-- to where it was. Merge the shots on the PC for more depth of field.
--
-- Either give `positions` ("595,615,635"), as ExtraStudio/ExtraCompanion do
-- after clamping them to the lens calibration for the current zoom
-- (luatools.focus_positions), or `count` + `step` around the current focus.
-- `min_pos`/`max_pos` (both non-zero) refuse anything outside that range.
-- Units are the lens driver's focus steps (about 590..710 on the F01 across
-- zoom; rfitamron reports the same driver). rfi.lens.focus() asserts (reboots
-- the camera) on a non-number, so every position is checked first.

local C = xly.config({
  positions = "",     -- comma-separated focus steps; empty = count/step around home
  count = 5,          -- 2..15 when positions is empty
  step = 20,          -- focus steps between shots
  min_pos = 0,        -- with max_pos: allowed range (0 = no range check)
  max_pos = 0,
  max_span = 200,     -- refuse brackets wider than this, end to end
  settle = 0.3,       -- seconds after each move before shooting
  log = "i:/lua/focusbracket.log",
})

xly.LOG_PATH = C.log ~= "" and C.log or nil

local function plan(home)
  local pos = {}
  if C.positions ~= "" then
    for p in string.gmatch(C.positions, "[^,%s]+") do
      local n = tonumber(p)
      assert(n and n == math.floor(n), "positions must be whole numbers: " .. p)
      pos[#pos + 1] = n
    end
  else
    assert(C.count >= 2 and C.count <= 15, "count must be 2..15")
    assert(C.step ~= 0, "step must be non-zero")
    local first = home - C.step * (C.count - 1) / 2
    for i = 0, C.count - 1 do pos[#pos + 1] = math.floor(first + C.step * i + 0.5) end
  end
  assert(#pos >= 2 and #pos <= 15, "need 2..15 positions")
  local lo, hi = pos[1], pos[1]
  for _, p in ipairs(pos) do
    if p < lo then lo = p end
    if p > hi then hi = p end
    if C.min_pos ~= 0 and C.max_pos ~= 0 then
      assert(p >= C.min_pos and p <= C.max_pos,
             string.format("position %d outside %d..%d", p, C.min_pos, C.max_pos))
    end
  end
  assert(hi - lo <= C.max_span, "bracket wider than max_span")
  return pos
end

local home = nil

xly.run("focusbracket", function()
  home = xly.focus()
  local pos = plan(home)
  xly.log("home focus %d, %d shots", home, #pos)
  for i, want in ipairs(pos) do
    local got = xly.focus(want)
    xly.sleep(C.settle)
    local ok = xly.capture()
    xly.log("shot %d/%d focus want %d got %d %s", i, #pos, want, got, ok and "" or "(timed out)")
  end
end, function()
  if home then
    local back = xly.focus(home)
    xly.log("focus restored to %d (home %d)", back, home)
  end
end)
