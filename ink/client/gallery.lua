local ffi = require("ffi")
local immich = require("immich")
local platform = require("platform")
local display = require("display")
local C = platform.C

ffi.cdef[[
typedef struct {
    int mark;
    bool locked, zoomed, busy;
    bool key_down[2], has_press;
    uint64_t ticket, last_press_ms;
} gallery_state;
typedef struct { int navigation, commit_mark; bool full_flash_before_image; uint64_t ticket; } gallery_plan;
bool gallery_toggle_mark(gallery_state *, int);
bool gallery_toggle_zoom(gallery_state *);
bool gallery_begin(gallery_state *, int, gallery_plan *);
bool gallery_finish(gallery_state *, uint64_t, bool, bool);
int gallery_pagepress(gallery_state *, unsigned, int, uint64_t);
]]

local policy = ffi.load("libgallery-native.so")
local marks = {[0] = false, [1] = "delete", [2] = "favorite"}
local mark_codes = {delete = 1, favorite = 2}
local navs = {previous = 0, redraw = 1, next = 2}
local root = assert(os.getenv("GALLERY_ROOT"))
local temp = assert(os.getenv("GALLERY_TEMP"))
local config_setup, config = pcall(immich.read_config, root .. "/config.conf")
local client = config_setup and immich.new(config)
math.randomseed(os.time() + math.floor(platform.millis() % 10000))

if arg[1] == "--check" then
    assert(config_setup, config)
    local account = client:account()
    local asset = client:choose(account, {})
    local bytes = client:preview(asset.id)
    local image = display.decode(bytes)
    local store = platform.Store.open(temp .. "/check.db", temp .. "/cache")
    store:save("check", {image = true})
    assert(store:load("check").image)
    store:preview("check", asset.id, bytes)
    assert(store:preview("check", asset.id) == bytes)
    print(string.format("Immich read-only check passed: %d x %d preview, SQLite working", image.w, image.h))
    return
end

local screen = display.new(root)
local touch, press = platform.inputs()
local power = C.open(temp .. "/power.fifo", 2050)
assert(power >= 0, "Power event channel is unavailable")
local native = ffi.new("gallery_state[1]")
local state, store, account, account_key, image, prefetch, worker, deferred, nav_ticket
local provisional, navigation_at, measurements
local album_counts, wake_refresh
local running, press_buffer, message = true, "", "正在连接 Immich"

local function save()
    store:save(account_key, state)
end

local function show(partial)
    if native[0].locked then return end
    if wake_refresh then
        partial, wake_refresh = "restore", false
    end
    screen:render({
        image = provisional and provisional.photo or image,
        zoom = not provisional and state and state.zoom, mark = not provisional and marks[native[0].mark],
        page = provisional and provisional.asset.page or (state and state.current and state.current.page),
        pages = account and account.pages, message = message,
        seen = album_counts and album_counts.seen, deleted = state and state.deleted,
        favorites = album_counts and album_counts.favorites,
    }, partial)
end

local function tell(text, detail)
    if detail then io.stderr:write(tostring(detail), "\n") end
    message = text
    show(image and "top" or nil)
end

local function start(work, callback, kind)
    assert(not worker, "Network worker already active")
    worker = platform.job_start(temp, work)
    worker.callback, worker.kind = callback, kind
end

local function stop_worker()
    if worker then
        platform.job_finish(worker, true)
        worker = nil
    end
end

local function decode_and_save(asset, bytes)
    local ok, photo = pcall(display.decode, bytes)
    if not ok then return nil, photo end
    store:preview(account_key, asset.id, bytes)
    return photo
end

local function random_photo(avoid_page)
    local ignored = {}
    if state.current then ignored[state.current.id] = true end
    for _, entry in ipairs(state.history) do ignored[entry.asset.id] = true end
    local asset = client:choose(account, ignored, avoid_page)
    return asset, client:preview(asset.id)
end

local function prefetch_one()
    if worker or prefetch or native[0].locked or state.pending or not state.current then return end
    local avoid = state.current.page
    start(function() return random_photo(avoid) end, function(ok, asset, bytes)
        if ok then prefetch = {asset = asset, bytes = bytes} end
    end, "prefetch")
end

local function load_photo(asset, callback)
    local cached = store:preview(account_key, asset.id)
    if cached then
        local photo, err = decode_and_save(asset, cached)
        if photo then callback(true, asset, photo); return end
        io.stderr:write(tostring(err), "\n")
    end
    start(function() return asset, client:preview(asset.id) end, function(ok, result, bytes)
        if not ok then callback(false, result); return end
        local photo, err = decode_and_save(result, bytes)
        callback(photo ~= nil, photo and result or err, photo)
    end, "read")
end

local function begin(direction)
    local candidate = ffi.new("gallery_plan[1]")
    if not policy.gallery_begin(native, navs[direction], candidate) then return false end
    nav_ticket = candidate[0].ticket
    navigation_at = platform.millis()
    return true
end

local function finish(success, flashed)
    if nav_ticket then
        assert(policy.gallery_finish(native, nav_ticket, success, flashed), "Invalid gallery transition")
        nav_ticket = nil
    end
end

local function update_deleted(plan, change)
    if plan and plan.mark == "delete" then state.deleted = math.max(0, state.deleted + change) end
end

local function read_album_counts()
    local ok, result = pcall(client.album_counts, client)
    if ok then return result end
    io.stderr:write("Immich album counts: ", tostring(result), "\n")
    return false
end

local function log_visible(direction, target)
    if not navigation_at then return end
    measurements = (measurements or 0) + 1
    if measurements <= 30 then
        print(string.format("gallery_visible_ms=%d direction=%s page=%s",
            platform.millis() - navigation_at, direction, target.page or "?"))
    end
    navigation_at = nil
end

local function move(target, photo, direction, plan)
    local displayed = provisional ~= nil
    if direction == "previous" then
        table.remove(state.history)
        update_deleted(plan, -1)
    elseif state.current then
        state.history[#state.history + 1] = {asset = state.current, plan = plan}
        if #state.history > config.undo_history then table.remove(state.history, 1) end
        update_deleted(plan, 1)
    end
    state.current, state.mark, state.zoom, state.pending = target, nil, nil, nil
    save()
    image, prefetch, message, provisional = photo, nil, nil, nil
    finish(true, true)
    prefetch_one()
    show(displayed and "top" or nil)
    log_visible(direction, target)
end

local function apply_pending(target, photo, mode)
    local transaction = assert(state.pending)
    local reverse = mode == "rollback" or transaction.direction == "previous"
    local feedback = not reverse and transaction.plan.mark
    screen:feedback(feedback)
    if mode ~= "rollback" then
        provisional = {asset = target, photo = photo}
        message = "正在确认操作"
    end
    start(function()
        client:apply(transaction.plan, reverse)
        return read_album_counts()
    end, function(ok, result)
        if not ok then
            provisional = nil
            finish(false, false)
            io.stderr:write(tostring(result), "\n")
            message = "操作待确认，下一张重试"
            show()
            return
        end
        album_counts = result
        if mode == "rollback" then
            state.pending, state.mark, native[0].mark = nil, nil, 0
            save()
            finish(false, false)
            tell("已撤销待确认操作")
            show()
            prefetch_one()
        else
            move(target, photo, transaction.direction, transaction.plan)
        end
    end, "write")
    if provisional then
        show()
        log_visible(transaction.direction, target)
    end
end

local function pending_action(direction)
    local pending = state.pending
    if direction == "redraw" then tell("请先处理待确认操作"); return end
    if not begin(direction) then return end
    if direction == "previous" and pending.direction == "next" then
        apply_pending(state.current, image, "rollback")
        return
    end
    load_photo(pending.target, function(ok, target, photo)
        if ok then apply_pending(target, photo)
        else finish(false, false); tell("待确认操作的预览不可用", target) end
    end)
end

local function first_photo()
    if native[0].locked or worker then return end
    if state.current then
        load_photo(state.current, function(ok, target, photo)
            if ok then
                image = photo
                message = state.pending and "有待确认操作，下一张重试" or nil
                show()
                prefetch_one()
            else
                tell("保存的照片不可用，点重抽一张", target)
            end
        end)
    else
        tell("正在读取照片")
        start(random_photo, function(ok, target, bytes)
            if not ok then tell("没有可显示的照片，点下一张重试", target); return end
            local photo, err = decode_and_save(target, bytes)
            if not photo then tell("照片预览解码失败，点下一张重试", err); return end
            screen:feedback(false)
            move(target, photo, "redraw")
        end, "read")
    end
end

local function connect()
    if not config_setup then tell("请检查 config.conf", config); return end
    tell("正在连接 Immich")
    start(function()
        local info = client:account()
        info.album_counts = read_album_counts()
        return info
    end, function(ok, info)
        if not ok then tell("连接失败，检查 Wi-Fi 后点下一张", info); return end
        account = info
        album_counts = info.album_counts
        account_key = config.base_url .. "/" .. account.owner
        store = platform.Store.open(root .. "/data/gallery.db", root .. "/cache")
        state = store:load(account_key) or {history = {}, deleted = 0}
        state.seen, state.favorites = nil, nil
        if state.page_size ~= config.page_size then
            if state.current then state.current.page = nil end
            if state.pending then state.pending.target.page = nil end
            for _, entry in ipairs(state.history) do entry.asset.page = nil end
            state.page_size = config.page_size
            save()
        end
        native[0].mark = mark_codes[state.mark] or 0
        native[0].zoomed = state.zoom ~= nil
        first_photo()
    end, "read")
end

local function navigate(direction)
    if native[0].locked or native[0].busy then return end
    if worker and worker.kind ~= "prefetch" then return end
    if not state then connect(); return end
    if state.pending then pending_action(direction); return end
    if not image and direction ~= "redraw" then first_photo(); return end
    if direction == "previous" and #state.history == 0 then tell("没有上一张"); return end
    if not begin(direction) then return end
    if direction ~= "next" then stop_worker() end
    if direction == "previous" then
        local previous = state.history[#state.history]
        load_photo(previous.asset, function(ok, target, photo)
            if not ok then finish(false, false); tell("上一张预览不可用", target); return end
            if previous.plan then
                state.pending = {target = target, direction = direction, plan = previous.plan}
                save()
                apply_pending(target, photo)
            else
                screen:feedback(false)
                move(target, photo, direction)
            end
        end)
        return
    end
    local function ready(ok, target, bytes)
        if not ok then finish(false, false); tell("照片读取失败，点下一张重试", target); return end
        local photo, err = decode_and_save(target, bytes)
        if not photo then finish(false, false); tell("照片预览解码失败", err); return end
        if direction == "redraw" or not state.current then
            screen:feedback(false)
            move(target, photo, direction)
            return
        end
        local asset, mark = state.current, marks[native[0].mark]
        start(function() return client:plan(asset, mark) end, function(prepared, result)
            if not prepared then finish(false, false); tell("操作准备失败，点下一张重试", result); return end
            state.pending = {target = target, direction = direction, plan = result}
            save()
            apply_pending(target, photo)
        end, "read")
    end
    if direction == "next" and worker and worker.kind == "prefetch" then
        worker.callback, worker.kind = ready, "read"
    elseif direction == "next" and prefetch then
        local cached = prefetch
        prefetch = nil
        ready(true, cached.asset, cached.bytes)
    else
        local avoid = state.current and state.current.page
        start(function() return random_photo(avoid) end, ready, "read")
    end
end

local last_tap, down, latest
local power_events

local function native_settings()
    if native[0].busy or (worker and worker.kind ~= "prefetch") then return end
    stop_worker()
    assert(platform.grab(touch, false), "Could not release touch to Kindle Quick Actions")
    if press then platform.grab(press, false) end
    local rc = os.execute("GALLERY_MENU_PARENT=" .. C.getpid() .. " /bin/sh " .. root .. "/bin/native-menu")
    assert(platform.grab(touch, true), "Could not reclaim touch from Kindle Quick Actions")
    if press then platform.grab(press, true) end
    platform.events(touch, function() end)
    if press then platform.events(press, function() end) end
    down, latest, last_tap, touch.tracking, touch.slot = nil, nil, nil, false, 0
    native[0].key_down[0], native[0].key_down[1], native[0].has_press = false, false, false
    local woke = power_events()
    if not native[0].locked and not woke then
        screen:reinit()
        if rc ~= 0 then message = "系统快捷操作未打开" end
        show("restore")
        if state then prefetch_one() end
    end
end

local function point()
    if not touch.raw_x or not touch.raw_y then return nil end
    local x = (touch.raw_x - touch.x.min) / (touch.x.max - touch.x.min) * (display.WIDTH - 1)
    local y = (touch.raw_y - touch.y.min) / (touch.y.max - touch.y.min) * (display.HEIGHT - 1)
    return {x = x, y = y}
end

local function tap(p)
    if p.y < display.TOP then
        if p.x >= 950 then running = false else native_settings() end
        return
    end
    if p.y >= display.HEIGHT - display.FOOT then
        last_tap = nil
        local button = math.min(5, math.floor(p.x * 5 / display.WIDTH) + 1)
        if button == 1 then navigate("previous")
        elseif button == 3 then navigate("redraw")
        elseif button == 5 then navigate("next")
        elseif image and not state.pending and policy.gallery_toggle_mark(native, button == 2 and 1 or 2) then
            state.mark = marks[native[0].mark] or nil
            save()
            local had_message = message ~= nil
            message = nil
            show("footer")
            if had_message then show("top") end
        end
    elseif image and p.y >= display.TOP and not state.pending then
        p.at = platform.millis()
        if last_tap and p.at - last_tap.at < 380 and math.abs(p.x - last_tap.x) < 70
            and math.abs(p.y - last_tap.y) < 70 and policy.gallery_toggle_zoom(native) then
            state.zoom = native[0].zoomed and {
                x = p.x / display.WIDTH,
                y = (p.y - display.TOP) / (display.HEIGHT - display.FOOT - display.TOP),
            } or nil
            last_tap = nil
            save()
            show()
        else
            last_tap = p
        end
    end
end

local function release(p)
    if not down or not p then return end
    local dx, dy = p.x - down.x, p.y - down.y
    if math.abs(dx) < 32 and math.abs(dy) < 32 then tap(p); return end
    if state and state.zoom and not native[0].busy and down.y >= display.TOP
        and down.y < display.HEIGHT - display.FOOT then
        state.zoom.x = math.max(0, math.min(1, state.zoom.x - dx / (2 * display.WIDTH)))
        state.zoom.y = math.max(0, math.min(1, state.zoom.y - dy / (2 * display.HEIGHT)))
        save()
        show()
    end
    last_tap = nil
end

local function touch_event(kind, code, value)
    if native[0].locked or not running then return end
    if kind == 3 then
        if code == 47 then touch.slot = value
        elseif touch.slot == 0 then
            if code == 53 then touch.raw_x = value
            elseif code == 54 then touch.raw_y = value
            elseif code == 57 then touch.tracking = value >= 0 end
        end
    elseif kind == 0 and code == 0 then
        if touch.tracking then
            latest = point()
            down = down or latest
        elseif down then
            release(latest)
            down, latest = nil, nil
        end
    elseif kind == 0 and code == 3 then
        down, latest, last_tap = nil, nil, nil
        touch.tracking = false
    end
end

local function page_event(kind, code, value)
    if kind ~= 1 then return end
    local key = policy.gallery_pagepress(native, code, value, platform.millis())
    if key == 1 then navigate("previous")
    elseif key == 2 then navigate("next") end
end

local function lock()
    if native[0].locked then return end
    if worker and worker.kind ~= "write" then stop_worker(); finish(false, false) end
    native[0].locked = true
    local picture = provisional and provisional.photo or image
    if picture and os.getenv("GALLERY_CUSTOM_LOCK") == "yes" then screen:lock(picture) end
end

local function wake()
    if not native[0].locked then return end
    platform.events(touch, function() end)
    if press then platform.events(press, function() end) end
    down, latest, last_tap, touch.tracking, touch.slot = nil, nil, nil, false, 0
    native[0].key_down[0], native[0].key_down[1], native[0].has_press = false, false, false
    native[0].locked = false
    screen:reinit()
    wake_refresh = true
    if deferred then
        local resume = deferred
        deferred = nil
        resume()
    else
        message = state and state.pending and "有待确认操作，下一张重试" or nil
        if not state then connect()
        elseif not image then first_photo()
        else show(); prefetch_one() end
    end
    if wake_refresh then show() end
end

power_events = function()
    local buffer = ffi.new("char[4096]")
    local count = C.read(power, buffer, 4096)
    if count <= 0 then return false end
    local woke = false
    press_buffer = press_buffer .. ffi.string(buffer, count)
    while true do
        local eol = press_buffer:find("\n", 1, true)
        if not eol then break end
        local event = press_buffer:sub(1, eol)
        press_buffer = press_buffer:sub(eol + 1)
        if event:find("goingToScreenSaver", 1, true) then lock()
        elseif event:find("outOfScreenSaver", 1, true) and native[0].locked then
            wake()
            woke = true
        end
    end
    return woke
end

local function deliver(job, cancel)
    if worker ~= job then return end
    worker = nil
    local ok, result, bytes = platform.job_finish(job, cancel)
    local function callback() job.callback(ok, result, bytes) end
    if native[0].locked then deferred = callback else callback() end
end

local function loop()
    connect()
    local sources = {
        {fd = power, ready = power_events},
        {fd = touch.fd, ready = function() platform.events(touch, touch_event) end},
    }
    if press then
        sources[#sources + 1] = {fd = press.fd, ready = function() platform.events(press, page_event) end}
    end
    while running do
        local job = worker
        local timeout = -1
        if job then
            timeout = math.max(0, math.ceil(job.deadline - platform.millis()))
            sources[#sources + 1] = {fd = job.fd, ready = function() deliver(job, false) end}
        end
        platform.poll(sources, timeout)
        if job then
            sources[#sources] = nil
            if worker == job and platform.millis() >= job.deadline then deliver(job, true) end
        end
    end
end

local ok, failure = xpcall(loop, debug.traceback)
stop_worker()
C.close(power)
C.close(touch.fd)
if press then C.close(press.fd) end
screen:close()
if not ok then error(failure, 0) end
