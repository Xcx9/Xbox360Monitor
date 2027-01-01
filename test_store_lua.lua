-- Simulate only the Aurora calls used by XMStore. No disk or network access.
local files={}
local requests=0
local title="415608CB"
local pkg="0123456789ABCDEF1234"
local dest="Usb0:\\Content\\GAMES_FREEBOT\\"..title.."\\00007000\\"..pkg
local hdd="Hdd1:\\Content\\0000000000000000\\"..title.."\\00007000\\"..pkg
local temp="Game:\\User\\Scripts\\Utility\\XMStore\\"
local data=dest..".data\\Data0000"
local hash=string.rep("f",40)
local selected = "Usb0:\\Content\\GAMES_FREEBOT\\"
local dirs = {["Usb0:\\"]=true, ["Hdd1:\\"]=true}
local confirm,corrupt,cancel=false,false,false
local last=""
local success="Установка завершена"
local function exists(path) return dirs[path] or path=="Usb0:\\Content\\GAMES_FREEBOT\\" or files[path]~=nil end
Script={
 ShowKeyboard=function(_,prompt)
    if prompt=="IPv4 компьютера" then return {Canceled=false, Buffer="192.168.0.10"} end
    return {Canceled=not selected, Buffer=selected}
 end,
 ShowMessageBox=function(_,msg,a,b)
    last=msg
    if b then assert(b=="Установить") end
    return {Button=confirm and 2 or 1,Canceled=false}
 end,
 ShowPopupList=function(_,_,names)
    assert(#names==2 and names[1]:find("Modern Warfare"))
    return {Canceled=false, Selected={Key=1}}
 end,
 SetStatus=function() end, SetProgress=function() end,
 GetBasePath=function() return temp end, IsCanceled=function() return cancel end
}
FileSystem={
 FileExists=exists, CreateDirectory=function(p) assert(confirm) dirs[p]=true end,
 GetFileSize=function(p) return #files[p] end,
 DeleteFile=function(p) assert(p==temp.."xm-part.tmp" or p:sub(-4)==".tmp") files[p]=nil end,
 CopyFile=function(a,b,overwrite) assert(not overwrite and not files[b]) files[b]=files[a] return true end,
 MoveFile=function(a,b,overwrite) assert(not overwrite and not files[b]) files[b]=files[a] files[a]=nil return true end
}
Aurora={Sha1HashFile=function(p) return corrupt and "bad" or hash end}
Http={
 Get=function(url)
    local text=string.format("XMSTORE1\n%s_%s|2|10|7|Modern Warfare\nEND\n",title,pkg)
    if url:find("/size/") then text=(url:sub(-1)=="0" and "7 " or "3 ")..hash.."\n" end
    return {Success=true,OutputData=text}
 end,
 GetEx=function(url,cb,where)
    requests=requests+1
    assert(confirm and cb(7,7)==0)
    if url:sub(-1)=="1" then assert(files[data]) end
    files[temp..where]=url:sub(-1)=="0" and "payload" or "end"
    return {Success=true}
 end
}
main()
assert(requests==0)
confirm=true
selected="Hdd1:\\Content\\0000000000000000\\"
files[hdd]="existing"
main()
assert(requests==0 and files[hdd]=="existing")
files[hdd]=nil
selected="Usb0:\\Content\\GAMES_FREEBOT\\"
cancel=true
main()
assert(requests==0)
cancel=false
corrupt=true
main()
assert(requests==1 and not files[dest] and not files[data] and not files[temp.."xm-part.tmp"])
corrupt=false
files[data]="payload"
main()
assert(requests==2 and files[dest]=="end" and last:find(success))
main()
assert(requests==2 and files[dest]=="end")
files[dest]=nil
files[data]=nil
main()
assert(requests==4 and files[data]=="payload" and last:find(success))

for _,bad in ipairs({"Flash:\\Games", "Hdd1:\\..\\Games", "Usb0:\\XMTrash", "Usb0:\\Content\\E123", "Usb2:\\Games", false}) do
    selected=bad
    main()
    assert(requests==4)
end
selected="Hdd1:/Games/Racing"
dest="Hdd1:\\Games\\Racing\\"..title.."\\00007000\\"..pkg
data=dest..".data\\Data0000"
main()
assert(requests==6 and files[dest]=="end" and files[data]=="payload")
main()
assert(requests==6)
