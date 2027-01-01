scriptTitle = "Xbox360Monitor Store"
scriptAuthor = "Xbox360Monitor"
scriptVersion = 2
scriptDescription = "Локальные игры с ПК. Выбор папки на USB или HDD перед установкой."
scriptIcon = "icon.png"
scriptPermissions = { "http", "filesystem" }

local address = ""
local usb = "Usb0:\\Content\\GAMES_FREEBOT\\"
local hdd = "Hdd1:\\Content\\0000000000000000\\"
local tmpFile = "xm-part.tmp"
local function url(path)
    return "http://" .. address .. ":8765/" .. path
end

local function message(text)
    Script.ShowMessageBox(scriptTitle, text, "OK")
end

local function changeAddress()
    local input = Script.ShowKeyboard(scriptTitle, "IPv4 компьютера", address, 0)
    if not input or input.Canceled then return false end
    local a,b,c,d = string.match(input.Buffer or "", "^(%d+)%.(%d+)%.(%d+)%.(%d+)$")
    if a then
        a,b,c,d = tonumber(a),tonumber(b),tonumber(c),tonumber(d)
        if b <= 255 and c <= 255 and d > 0 and d < 255 and
            (a == 10 or (a == 192 and b == 168) or (a == 172 and b >= 16 and b <= 31)) then
            address = string.format("%d.%d.%d.%d",a,b,c,d)
            return true
        end
    end
    message("Нужен локальный IPv4 компьютера.")
    return false
end

local function catalog()
    Script.SetStatus("Запрос каталога " .. address)
    local response = Http.Get(url("games.txt"))
    if not response or not response.Success then return nil end
    local list = {}
    local data = string.match(response.OutputData or "", "^XMSTORE1\n(.-)\nEND\n")
    if not data then return nil end
    for line in string.gmatch(data, "[^\n]+") do
        local id, pkg, count, bytes, temp, name = string.match(line,
            "^([A-F0-9]+)_([A-F0-9]+)|(%d+)|(%d+)|(%d+)|([^|]+)$")
        if not id or #id ~= 8 or #pkg < 20 or #pkg > 42 or tonumber(count)<2 or
           tonumber(count)>10000 or tonumber(temp)>170459136 or #list>=500 then return nil end
        local dir = id .. "\\00007000\\"
        local onUSB = FileSystem.FileExists(usb .. dir .. pkg)
        local onHDD = FileSystem.FileExists(hdd .. dir .. pkg)
        local label = (onUSB and "[USB] " or onHDD and "[HDD] " or "") .. name
        local size = string.format("%.2f ГиБ", tonumber(bytes)/1073741824)
        list[#list+1] = { key=id.."_"..pkg, dir=dir, pkg=pkg, count=tonumber(count),
            name=name, label=label.."  /  "..size, usb=onUSB, hdd=onHDD, size=size,
            temp=math.ceil(tonumber(temp)/1048576), bytes=tonumber(bytes) }
    end
    return list
end

local function progress(total, transferred)
    if Script.IsCanceled() then return 1 end
    if total and total>0 then Script.SetProgress(transferred,total) end
    return 0
end

local function matches(path, size, hash)
    if not FileSystem.FileExists(path) or FileSystem.GetFileSize(path) ~= size then return false end
    local got = Aurora.Sha1HashFile(path)
    return got and string.lower(got) == hash
end

local function download(key, dest, size, hash)
    if FileSystem.FileExists(dest) then
        if matches(dest, size, hash) then return true end
        return false, "Другой файл с таким именем уже существует. Замена запрещена."
    end
    local temp = Script.GetBasePath() .. tmpFile
    local stage = dest .. ".tmp"
    if FileSystem.FileExists(temp) or FileSystem.FileExists(stage) then
        return false, "Остался временный файл. Проверь папки перед повтором."
    end
    local dl = Http.GetEx(url("file/"..key), progress, tmpFile)
    if not dl or not dl.Success or Script.IsCanceled() or not matches(temp,size,hash) then
        if FileSystem.FileExists(temp) then FileSystem.DeleteFile(temp) end
        return false, "Передача остановлена. Проверь сеть и свободное место."
    end
    local copied = FileSystem.CopyFile(temp,stage,false,progress)
    FileSystem.DeleteFile(temp)
    if not copied or Script.IsCanceled() or not matches(stage,size,hash) then
        if FileSystem.FileExists(stage) then FileSystem.DeleteFile(stage) end
        return false, "Не удалось проверить файл на диске. Проверь свободное место."
    end
    if FileSystem.FileExists(dest) or not FileSystem.MoveFile(stage,dest,false) then
        FileSystem.DeleteFile(stage)
        return false, "Не удалось сохранить файл на диске."
    end
    return true
end

local function destination()
    local input = Script.ShowKeyboard(scriptTitle, "Папка игр, например Usb0:\\Games или Hdd1:\\Games", usb, 0)
    if not input or input.Canceled then return nil end
    local text = (input.Buffer or ""):gsub("/", "\\")
    if text == "" then text = usb end
    local disk, rest = text:match("^([%w]+):\\(.*)$")
    local drives = {usb0="Usb0", usb1="Usb1", usb2="Usb2", hdd1="Hdd1"}
    local drive = disk and drives[disk:lower()]
    if not drive then message("Укажи путь на Usb0, Usb1, Usb2 или Hdd1.") return nil end
    local root = drive .. ":\\"
    local folders = {}
    local base = root
    for part in rest:gmatch("[^\\]+") do
        if #part > 42 or part:find('[%c:*?"<>|]') or part:find("^[. ]") or part:find("[. ]$") then
            message("Недопустимое имя папки.") return nil
        end
        folders[#folders+1] = part
        base = base .. part .. "\\"
    end
    local first = (folders[1] or ""):lower()
    local second = (folders[2] or ""):lower()
    if first=="xmtrash" or first=="xmtransfer" or first=="profiles" or first=="saves"
        or first=="system volume information" or first=="$recycle.bin"
        or (first=="content" and second~="games_freebot" and second~="0000000000000000") then
        message("Выбери папку для игр.") return nil
    end
    if not FileSystem.FileExists(base) and not FileSystem.FileExists(root) then
        message("Диск недоступен: "..drive) return nil
    end
    return base, root, folders
end

local function install(game)
    local base, root, folders = destination()
    if not base then return end
    if FileSystem.FileExists(base .. game.dir .. game.pkg) then
        message("Игра уже в выбранной папке. Файлы останутся без изменений.") return
    end
    if not Aurora.Sha1HashFile or not Http.GetEx then
        message("В этой версии Aurora нет нужных функций загрузки или проверки.") return
    end
    local dir = base .. game.dir
    local confirm = Script.ShowMessageBox("Установка игры",game.name.."\n"..dir..
        "\nПроверь свободное место. На выбранном диске нужно "..game.size..
        ", на диске Aurora временно "..game.temp.." МиБ плюс запас.\nПродолжить?", "Отмена","Установить")
    if not confirm or confirm.Canceled or confirm.Button ~= 2 then return end
    local parts = dir .. game.pkg .. ".data\\"
    local parent = root
    for _,part in ipairs(folders) do
        parent = parent .. part .. "\\"
        if not FileSystem.FileExists(parent) then FileSystem.CreateDirectory(parent) end
    end
    FileSystem.CreateDirectory(base .. game.key:sub(1,8) .. "\\")
    FileSystem.CreateDirectory(dir)
    FileSystem.CreateDirectory(parts)
    if not FileSystem.FileExists(parts) then message("Не удалось создать "..parts) return end
    local remaining = game.bytes
    for n=0,game.count-1 do
        if Script.IsCanceled() then return end
        local key = game.key .. "/" .. n
        Script.SetStatus(string.format("Файл %d из %d",n+1,game.count))
        local meta = Http.Get(url("size/"..key))
        if not meta or not meta.Success then message("Нет ответа от ПК.") return end
        local size,hash = string.match(meta.OutputData or "", "^(%d+) ([0-9a-f]+)\n")
        size = tonumber(size)
        if not size or size<1 or size>170459136 or #hash~=40 then
            message("Ошибка описания файла.") return
        end
        remaining = remaining - size
        local last = n==game.count-1
        if remaining<0 or (last and remaining~=0) then message("Изменился размер игры.") return end
        local dest = last and (dir .. game.pkg) or (parts .. string.format("Data%04d",n))
        local ok,reason = download(key,dest,size,hash)
        if not ok then message(reason.."\nПри повторе проверенные части будут использованы снова.") return end
    end
    message("Установка завершена. Обнови список игр в Aurora.")
end

function main()
    if address == "" and not changeAddress() then return end
    while true do
        local games = catalog()
        if not games then
            local answer=Script.ShowMessageBox(scriptTitle, "Нет каталога на "..address..
                ". Запусти магазин на ПК и проверь сеть.","Выйти","Другой IP","Повторить")
            if not answer or answer.Canceled or answer.Button==1 then return end
            if answer.Button==2 and not changeAddress() then return end
        else
            local labels={}
            for i,g in ipairs(games) do labels[i]=g.label end
            labels[#labels+1]="Изменить IP компьютера"
            local choice = Script.ShowPopupList(scriptTitle,"Нет игр",labels)
            if not choice or choice.Canceled or not choice.Selected then return end
            local selected = games[choice.Selected.Key]
            if selected then install(selected) return end
            if not changeAddress() then return end
        end
    end
end
