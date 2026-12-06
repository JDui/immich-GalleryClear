local ffi = require("ffi")
local platform = require("platform")

ffi.cdef[[
int WebPGetInfo(const uint8_t *, size_t, int *, int *);
uint8_t *WebPDecodeRGBInto(const uint8_t *, size_t, uint8_t *, size_t, int);
void *tjInitDecompress(void);
int tjDecompressHeader3(void *, const unsigned char *, unsigned long, int *, int *, int *, int *);
int tjDecompress2(void *, const unsigned char *, unsigned long, unsigned char *,
                  int, int, int, int, int);
int tjDestroy(void *);
int gallery_screen_open(const char *);
void gallery_screen_close(int);
int gallery_screen_reinit(int);
int gallery_screen_draw(int, const uint8_t *, int, int, int, bool, bool);
int gallery_screen_text(int, const char *, short, short, short, short, short, bool, bool);
int gallery_screen_refresh(int, unsigned, unsigned, unsigned, bool);
]]

local WIDTH, HEIGHT, TOP, FOOT = 1072, 1448, 64, 96
local webp = ffi.load("libwebp.so.7")
local jpeg = ffi.load("libturbojpeg.so.0.5.0")
local driver = ffi.load("libgallery-native.so")

local function decode(data)
    assert(type(data) == "string" and #data > 12, "Empty photo preview")
    local dimensions = ffi.new("int[4]")
    local is_webp = data:sub(1, 4) == "RIFF" and data:sub(9, 12) == "WEBP"
    local handle
    if is_webp then
        assert(webp.WebPGetInfo(data, #data, dimensions, dimensions + 1) == 1, "Invalid WebP preview")
    elseif data:sub(1, 2) == "\255\216" then
        handle = jpeg.tjInitDecompress()
        assert(handle ~= nil, "Could not initialize JPEG decoder")
        if jpeg.tjDecompressHeader3(handle, data, #data, dimensions, dimensions + 1,
                dimensions + 2, dimensions + 3) ~= 0 then
            jpeg.tjDestroy(handle)
            error("Invalid JPEG preview")
        end
    else
        error("Preview is neither JPEG nor WebP")
    end
    local w, h = dimensions[0], dimensions[1]
    if w < 1 or h < 1 or w * h > 8 * 1024 * 1024 then
        if handle then jpeg.tjDestroy(handle) end
        error("Preview dimensions exceed supported limits")
    end
    local gray = ffi.new("uint8_t[?]", w * h)
    if is_webp then
        local rgb = ffi.new("uint8_t[?]", w * h * 3)
        assert(webp.WebPDecodeRGBInto(data, #data, rgb, w * h * 3, w * 3) ~= nil, "WebP decode failed")
        for i = 0, w * h - 1 do
            local j = i * 3
            gray[i] = (77 * rgb[j] + 150 * rgb[j + 1] + 29 * rgb[j + 2]) / 256
        end
    else
        local result = jpeg.tjDecompress2(handle, data, #data, gray, w, w, h, 6, 0)
        jpeg.tjDestroy(handle)
        assert(result == 0, "JPEG decode failed")
    end
    return {pixels = gray, w = w, h = h}
end

local function checked(code, operation)
    if code < 0 then error(string.format("FBInk %s failed (%d)", operation, code), 0) end
    return code
end

local Display = {}
Display.__index = Display

function Display.new(root)
    local fd = checked(driver.gallery_screen_open(root .. "/fonts/GalleryInk.otf"), "open")
    return setmetatable({
        fd = fd,
        canvas = ffi.new("uint8_t[?]", WIDTH * HEIGHT),
    }, Display)
end

function Display:close()
    driver.gallery_screen_close(self.fd)
end

function Display:reinit()
    checked(driver.gallery_screen_reinit(self.fd), "reinit")
end

function Display:rect(left, top, width, height, color)
    for y = top, top + height - 1 do
        ffi.fill(self.canvas + y * WIDTH + left, width, color)
    end
end

local function clamp(value, low, high)
    return math.min(high, math.max(value, low))
end

function Display:photo(image, cover, zoom)
    local y0, h = cover and 0 or TOP, cover and HEIGHT or HEIGHT - TOP - FOOT
    local ratio_x = WIDTH / image.w
    local ratio_y = h / image.h
    local scale = cover and math.max(ratio_x, ratio_y) or math.min(ratio_x, ratio_y)
    if zoom then scale = scale * 2 end
    local w = image.w * scale
    local sh = image.h * scale
    local x = w <= WIDTH and (WIDTH - w) / 2 or clamp(WIDTH / 2 - w * (zoom and zoom.x or 0.5), WIDTH - w, 0)
    local y = sh <= h and (h - sh) / 2 or clamp(h / 2 - sh * (zoom and zoom.y or 0.5), h - sh, 0)
    local left, right = math.max(0, math.ceil(x)), math.min(WIDTH - 1, math.floor(x + w - 0.001))
    local top, bottom = math.max(0, math.ceil(y)), math.min(h - 1, math.floor(y + sh - 0.001))
    local xmap = ffi.new("int[?]", WIDTH)
    for u = left, right do xmap[u] = clamp(math.floor((u - x) / scale), 0, image.w - 1) end
    for v = top, bottom do
        local row = clamp(math.floor((v - y) / scale), 0, image.h - 1) * image.w
        local target = self.canvas + (v + y0) * WIDTH
        for u = left, right do target[u] = image.pixels[row + xmap[u]] end
    end
end

function Display:frame(top, height, dither, flash)
    checked(driver.gallery_screen_draw(self.fd, self.canvas + top * WIDTH, WIDTH, top, height,
        dither, flash), "draw")
end

function Display:text(value, px, top, bottom, left, right, centered, invert)
    checked(driver.gallery_screen_text(self.fd, value, px, top, HEIGHT - bottom, left, WIDTH - right,
        centered, invert), "text")
end

function Display:refresh(top, height, flash)
    if height > 0 and driver.gallery_screen_refresh(self.fd, WIDTH, top, height, false) >= 0 then return end
    checked(driver.gallery_screen_refresh(self.fd, 0, 0, 0, flash == true), "refresh")
end

function Display:lock(image)
    self:rect(0, 0, WIDTH, HEIGHT, 255)
    if image then self:photo(image, true) end
    self:frame(0, HEIGHT, true, true)
end

function Display:feedback(mark)
    self:rect(0, 0, WIDTH, HEIGHT, 255)
    if mark == "delete" then
        for y = -85, 85 do
            self:rect(524 + y, 724 + y, 24, 1, 0)
            self:rect(524 - y, 724 + y, 24, 1, 0)
        end
    elseif mark == "favorite" then
        for y = -92, 92 do
            local w = y <= 0 and (y + 92) or (92 - y)
            if w > 0 then self:rect(536 - w, 724 + y, w * 2, 1, 0) end
        end
        self:rect(446, 713, 180, 22, 0)
    end
    self:frame(0, HEIGHT, false, true)
end

function Display:header(state)
    self:rect(0, 0, WIDTH, TOP, 255)
    self:rect(0, TOP - 2, WIDTH, 2, 0)
    self:frame(0, TOP, false, false)
    local status = state.message or string.format("%s/%s  已看%s  删除%d  收藏%s",
        state.page or "?", state.pages or "?", state.seen or "?", state.deleted or 0, state.favorites or "?")
    self:text(status, 30, 7, TOP - 3, 15, 780, false, false)
    local battery = platform.read_file("/sys/devices/system/wario_battery/wario_battery0/battery_capacity")
    battery = battery and battery:match("%d+") or "?"
    self:text(os.date("%H:%M") .. "  " .. battery .. "%", 27, 9, TOP - 3, 760, 956, true, false)
    self:text("退出", 29, 9, TOP - 3, 957, WIDTH, true, false)
end

function Display:footer(state)
    local top = HEIGHT - FOOT
    local titles = {"上一张", "删除", "重抽一张", "收藏", "下一张"}
    self:rect(0, top, WIDTH, FOOT, 255)
    self:rect(0, top, WIDTH, 2, 0)
    for index = 1, #titles do
        local left = math.floor((index - 1) * WIDTH / #titles)
        local right = math.floor(index * WIDTH / #titles)
        local selected = (index == 2 and state.mark == "delete") or (index == 4 and state.mark == "favorite")
        if selected then self:rect(left, top + 2, right - left, FOOT - 2, 0) end
        if index > 1 then self:rect(left, top, 2, FOOT, 0) end
    end
    self:frame(top, FOOT, false, false)
    for index, title in ipairs(titles) do
        local left = math.floor((index - 1) * WIDTH / #titles)
        local right = math.floor(index * WIDTH / #titles)
        local selected = (index == 2 and state.mark == "delete") or (index == 4 and state.mark == "favorite")
        self:text(title, 36, HEIGHT - FOOT + 23, HEIGHT - 3, left + 5, right - 3, true, selected)
    end
end

function Display:render(state, partial)
    if partial == "top" then
        self:header(state)
        self:refresh(0, TOP)
        return
    elseif partial == "footer" then
        self:footer(state)
        self:refresh(HEIGHT - FOOT, FOOT)
        return
    end
    self:rect(0, TOP, WIDTH, HEIGHT - TOP - FOOT, 255)
    if state.image then self:photo(state.image, false, state.zoom) end
    self:frame(TOP, HEIGHT - TOP - FOOT, true, false)
    self:header(state)
    self:footer(state)
    self:refresh(0, 0, partial == "restore")
end

return {new = Display.new, decode = decode, WIDTH = WIDTH, HEIGHT = HEIGHT, TOP = TOP, FOOT = FOOT}
