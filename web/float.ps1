Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$ErrorActionPreference = "SilentlyContinue"
try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}
$toolboxPort = 8765
$selectedPort = 0
if ([int]::TryParse($env:BILI_TOOLBOX_PORT, [ref]$selectedPort) -and $selectedPort -ge 1 -and $selectedPort -le 65535) {
    $toolboxPort = $selectedPort
}
$base = "http://127.0.0.1:$toolboxPort"

function Invoke-ToolboxPost([string]$Route, [hashtable]$Payload) {
    # Windows PowerShell 5.1 的字符串请求体可能按本机代码页编码。
    $json = ConvertTo-Json -InputObject $Payload -Compress
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($json)
    Invoke-RestMethod -Uri "$base/api/$Route" -Method Post -Body $bytes -ContentType "application/json; charset=utf-8" -TimeoutSec 35 -ErrorAction Stop
}

$form = New-Object System.Windows.Forms.Form
$form.Text = "弹幕悬浮窗"
$form.ClientSize = New-Object System.Drawing.Size(366, 204)
$form.TopMost = $true
$form.Opacity = 0.78
$form.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::FixedToolWindow
$form.StartPosition = [System.Windows.Forms.FormStartPosition]::Manual
$wa = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea
$form.Location = New-Object System.Drawing.Point(($wa.Width - 400), ($wa.Height - 280))
$form.BackColor = [System.Drawing.Color]::FromArgb(24, 27, 34)
$form.ForeColor = [System.Drawing.Color]::White
$form.Font = New-Object System.Drawing.Font("Microsoft YaHei", 9)

$lbl = New-Object System.Windows.Forms.Label
$lbl.Text = "弹幕"
$lbl.Location = New-Object System.Drawing.Point(12, 10)
$lbl.Size = New-Object System.Drawing.Size(240, 18)
$lbl.ForeColor = [System.Drawing.Color]::FromArgb(139,147,161)
$form.Controls.Add($lbl)

$messageBox = New-Object System.Windows.Forms.TextBox
$messageBox.Location = New-Object System.Drawing.Point(12, 32)
$messageBox.Size = New-Object System.Drawing.Size(252, 26)
$messageBox.MaxLength = 20
$messageBox.BackColor = [System.Drawing.Color]::FromArgb(17,20,26)
$messageBox.ForeColor = [System.Drawing.Color]::White
$messageBox.BorderStyle = [System.Windows.Forms.BorderStyle]::FixedSingle
$form.Controls.Add($messageBox)

$btnSend = New-Object System.Windows.Forms.Button
$btnSend.Text = "发送"
$btnSend.Location = New-Object System.Drawing.Point(272, 30)
$btnSend.Size = New-Object System.Drawing.Size(80, 30)
$btnSend.FlatStyle = 'Flat'
$btnSend.BackColor = [System.Drawing.Color]::FromArgb(251,114,153)
$btnSend.ForeColor = [System.Drawing.Color]::White
$form.Controls.Add($btnSend)

$btnEmo = New-Object System.Windows.Forms.Button
$btnEmo.Text = "表情"
$btnEmo.Location = New-Object System.Drawing.Point(12, 70)
$btnEmo.Size = New-Object System.Drawing.Size(44, 28)
$btnEmo.FlatStyle = 'Flat'
$btnEmo.BackColor = [System.Drawing.Color]::FromArgb(30,34,43)
$btnEmo.ForeColor = [System.Drawing.Color]::White
$form.Controls.Add($btnEmo)

$btnAuto = New-Object System.Windows.Forms.Button
$btnAuto.Text = "自动发送"
$btnAuto.Location = New-Object System.Drawing.Point(62, 70)
$btnAuto.Size = New-Object System.Drawing.Size(84, 28)
$btnAuto.FlatStyle = 'Flat'
$btnAuto.BackColor = [System.Drawing.Color]::FromArgb(30,34,43)
$btnAuto.ForeColor = [System.Drawing.Color]::White
$form.Controls.Add($btnAuto)

$numInt = New-Object System.Windows.Forms.NumericUpDown
$numInt.Location = New-Object System.Drawing.Point(152, 72)
$numInt.Size = New-Object System.Drawing.Size(54, 24)
$numInt.Minimum = 5
$numInt.Maximum = 600
$numInt.Value = 10
$form.Controls.Add($numInt)

$lblInt = New-Object System.Windows.Forms.Label
$lblInt.Text = "秒"
$lblInt.Location = New-Object System.Drawing.Point(210, 74)
$lblInt.Size = New-Object System.Drawing.Size(20, 18)
$lblInt.ForeColor = [System.Drawing.Color]::FromArgb(139,147,161)
$form.Controls.Add($lblInt)

$status = New-Object System.Windows.Forms.Label
$status.Text = "就绪"
$status.Location = New-Object System.Drawing.Point(234, 74)
$status.Size = New-Object System.Drawing.Size(120, 18)
$status.ForeColor = [System.Drawing.Color]::FromArgb(139,147,161)
$form.Controls.Add($status)

$emoPanel = New-Object System.Windows.Forms.FlowLayoutPanel
$emoPanel.Location = New-Object System.Drawing.Point(12, 104)
$emoPanel.Size = New-Object System.Drawing.Size(342, 88)
$emoPanel.AutoScroll = $true
$emoPanel.WrapContents = $false
$emoPanel.FlowDirection = [System.Windows.Forms.FlowDirection]::LeftToRight
$emoPanel.BackColor = [System.Drawing.Color]::FromArgb(17,20,26)
$emoPanel.Visible = $false
$form.Controls.Add($emoPanel)

$script:autoOn = $false
$script:curEmo = ""
$script:emoLoaded = $false
$script:emoRoom = $null
$script:roomId = 0
$script:account = ""

function Clear-ToolboxEmoticons {
    $script:emoRoom = $null
    $script:curEmo = ""
    $script:emoLoaded = $false
    $emoPanel.Visible = $false
    foreach ($item in @($emoPanel.Controls)) {
        if ($item.Image) { $item.Image.Dispose() }
        $item.Dispose()
    }
    $emoPanel.Controls.Clear()
}

function Update-ToolboxRoom($Snapshot) {
    $account = "$($Snapshot.logged_in)/$($Snapshot.uname)"
    if ($script:roomId -ne $Snapshot.room_id -or $script:account -ne $account) {
        Clear-ToolboxEmoticons
        $script:roomId = $Snapshot.room_id
        $script:account = $account
    }
    if ($script:roomId) {
        $lbl.Text = "弹幕  ·  #$script:roomId  $($Snapshot.anchor)"
    } else {
        $lbl.Text = "弹幕  ·  未识别直播间"
    }
}

function Test-ToolboxRoom {
    if (-not $script:roomId) {
        try {
            $st = Invoke-RestMethod -Uri "$base/api/status" -TimeoutSec 5 -ErrorAction Stop
            Update-ToolboxRoom $st
        } catch { $status.Text = "无法读取房间"; return $false }
    }
    if (-not $script:roomId) { $status.Text = "先识别直播间"; return $false }
    return $true
}

$btnSend.Add_Click({
    $t = $messageBox.Text.Trim()
    if (-not $t) { $status.Text = "先输入内容"; return }
    if (-not (Test-ToolboxRoom)) { return }
    $status.Text = "发送中..."
    try {
        $r = Invoke-ToolboxPost "danmaku/send" @{ text = $t; room_id = $script:roomId }
        if ($r.ok) { $status.Text = "已发送"; $messageBox.Text = "" }
        else { $status.Text = [string]$r.message }
    } catch { $status.Text = "发送失败" }
    $messageBox.Focus()
})

$btnEmo.Add_Click({
    $emoPanel.Visible = -not $emoPanel.Visible
    if (-not $emoPanel.Visible) { return }
    $btnEmo.Enabled = $false
    $status.Text = "加载表情..."
    [System.Windows.Forms.Application]::DoEvents()
    $wc = $null
    try {
        $st = Invoke-RestMethod -Uri "$base/api/status" -TimeoutSec 25 -ErrorAction Stop
        Update-ToolboxRoom $st
        if (-not $st.room_id) { $status.Text = "先识别直播间"; return }
        $emoPanel.Visible = $true
        if ($script:emoLoaded) { $status.Text = "选个表情"; return }
        $room = $st.room_id
        $script:emoRoom = $room
        $r = Invoke-RestMethod -Uri "$base/api/emoticons?room_id=$room" -TimeoutSec 25 -ErrorAction Stop
        if (-not $r.ok) { $status.Text = [string]$r.message; return }
        $wc = New-Object System.Net.WebClient
        $n = 0
        foreach ($pkg in $r.packages) {
            foreach ($e in $pkg.items) {
                if ($script:emoRoom -ne $room) { return }
                try {
                    $u = $base + "/api/emoimg?u=" + [uri]::EscapeDataString($e.url)
                    $bytes = $wc.DownloadData($u)
                    if ($bytes.Length -lt 100) { continue }
                    $ms = New-Object System.IO.MemoryStream(,$bytes)
                    $img = [System.Drawing.Image]::FromStream($ms)
                    $pb = New-Object System.Windows.Forms.PictureBox
                    $pb.Size = New-Object System.Drawing.Size(40, 40)
                    $pb.SizeMode = [System.Windows.Forms.PictureBoxSizeMode]::Zoom
                    $pb.Image = $img
                    $pb.Tag = $e.unique
                    $pb.Cursor = [System.Windows.Forms.Cursors]::Hand
                    $pb.Add_Click({
                        $script:curEmo = [string]$this.Tag
                        try {
                            $rr = Invoke-ToolboxPost "danmaku/send" @{ emoticon = [string]$this.Tag; room_id = $script:emoRoom }
                            if ($rr.ok) { $status.Text = "表情已发" } else { $status.Text = [string]$rr.message }
                        } catch { $status.Text = "发送失败" }
                    })
                    $emoPanel.Controls.Add($pb)
                    $n++
                    if ($n % 12 -eq 0) {
                        $status.Text = "加载 $n 个..."
                        [System.Windows.Forms.Application]::DoEvents()
                    }
                } catch {}
            }
        }
        if ($script:emoRoom -ne $room) { return }
        $script:emoLoaded = $n -gt 0
        $status.Text = "共 $n 个表情"
    } catch { $status.Text = "表情加载失败" }
    finally {
        if ($wc) { $wc.Dispose() }
        $btnEmo.Enabled = $true
    }
})

$btnAuto.Add_Click({
    if (-not $script:autoOn) {
        $t = $messageBox.Text.Trim()
        $emo = ""
        if (-not $t) { $emo = $script:curEmo }
        if (-not $t -and -not $emo) { $status.Text = "先输入或选表情"; return }
        if (-not (Test-ToolboxRoom)) { return }
        $body = @{ text = $t; emoticon = $emo; interval = [int]$numInt.Value; room_id = $script:roomId }
        if ($emo) { $body.room_id = $script:emoRoom }
        try {
            $reply = Invoke-ToolboxPost "repeat/start" $body
        } catch { $status.Text = "启动失败"; return }
        if ($reply.ok) {
            $script:autoOn = $true
            $btnAuto.Text = "停止自动"
            $btnAuto.BackColor = [System.Drawing.Color]::FromArgb(46,204,113)
            if ($emo) { $status.Text = "自动发表情中" } else { $status.Text = "自动发文字中" }
        } else {
            $status.Text = [string]$reply.message
        }
    } else {
        try {
            $reply = Invoke-ToolboxPost "repeat/stop" @{}
            if (-not $reply.ok) { $status.Text = [string]$reply.message; return }
        } catch { $status.Text = "停止未确认"; return }
        $script:autoOn = $false
        $btnAuto.Text = "自动发送"
        $btnAuto.BackColor = [System.Drawing.Color]::FromArgb(30,34,43)
        $status.Text = "已停止"
    }
})

$messageBox.Add_KeyDown({
    param($sender, $e)
    if ($e.KeyCode -eq [System.Windows.Forms.Keys]::Enter) {
        $btnSend.PerformClick()
        $e.SuppressKeyPress = $true
    }
})

$syncTimer = New-Object System.Windows.Forms.Timer
$syncTimer.Interval = 3000
$syncTimer.Add_Tick({
    try {
        $st = Invoke-RestMethod -Uri "$base/api/status" -TimeoutSec 3 -ErrorAction Stop
        Update-ToolboxRoom $st
        if ($st.repeat_running) {
            if (-not $script:autoOn) {
                $script:autoOn = $true
                $btnAuto.Text = "停止自动"
                $btnAuto.BackColor = [System.Drawing.Color]::FromArgb(46,204,113)
            }
            $status.Text = "自动中 $($st.repeat_count) 条"
        } elseif ($script:autoOn) {
            $script:autoOn = $false
            $btnAuto.Text = "自动发送"
            $btnAuto.BackColor = [System.Drawing.Color]::FromArgb(30,34,43)
            $status.Text = "已停止"
        }
    } catch {}
})
$syncTimer.Start()

$form.Add_Shown({ $messageBox.Focus() })
$form.Add_FormClosed({
    $syncTimer.Stop()
    $syncTimer.Dispose()
    Clear-ToolboxEmoticons
})
[System.Windows.Forms.Application]::Run($form)
