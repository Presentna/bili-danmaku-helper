Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$ErrorActionPreference = "SilentlyContinue"
try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}
$base = "http://127.0.0.1:8765"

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

$input = New-Object System.Windows.Forms.TextBox
$input.Location = New-Object System.Drawing.Point(12, 32)
$input.Size = New-Object System.Drawing.Size(252, 26)
$input.MaxLength = 20
$input.BackColor = [System.Drawing.Color]::FromArgb(17,20,26)
$input.ForeColor = [System.Drawing.Color]::White
$input.BorderStyle = [System.Windows.Forms.BorderStyle]::FixedSingle
$form.Controls.Add($input)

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

$btnSend.Add_Click({
    $t = $input.Text.Trim()
    if (-not $t) { $status.Text = "先输入内容"; return }
    $status.Text = "发送中..."
    try {
        $body = @{ text = $t } | ConvertTo-Json -Compress
        $r = Invoke-RestMethod -Uri "$base/api/danmaku/send" -Method Post -Body $body -ContentType "application/json" -TimeoutSec 15
        if ($r.ok) { $status.Text = "已发送"; $input.Text = "" }
        else { $status.Text = [string]$r.message }
    } catch { $status.Text = "发送失败" }
    $input.Focus()
})

$btnEmo.Add_Click({
    $emoPanel.Visible = -not $emoPanel.Visible
    if (-not $emoPanel.Visible) { return }
    if ($script:emoLoaded) { $status.Text = "选个表情"; return }
    $status.Text = "加载表情..."
    [System.Windows.Forms.Application]::DoEvents()
    try {
        $r = Invoke-RestMethod -Uri "$base/api/emoticons" -TimeoutSec 25
        if (-not $r.ok) { $status.Text = [string]$r.message; return }
        $wc = New-Object System.Net.WebClient
        $n = 0
        foreach ($pkg in $r.packages) {
            foreach ($e in $pkg.items) {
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
                        $body = @{ emoticon = [string]$this.Tag } | ConvertTo-Json -Compress
                        try {
                            $rr = Invoke-RestMethod -Uri "$base/api/danmaku/send" -Method Post -Body $body -ContentType "application/json" -TimeoutSec 15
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
        $script:emoLoaded = $true
        $status.Text = "共 $n 个表情"
    } catch { $status.Text = "表情加载失败" }
})

$btnAuto.Add_Click({
    if (-not $script:autoOn) {
        $t = $input.Text.Trim()
        $emo = ""
        if (-not $t) { $emo = $script:curEmo }
        if (-not $t -and -not $emo) { $status.Text = "先输入或选表情"; return }
        $body = @{ text = $t; emoticon = $emo; interval = [int]$numInt.Value } | ConvertTo-Json -Compress
        try { Invoke-RestMethod -Uri "$base/api/repeat/start" -Method Post -Body $body -ContentType "application/json" -TimeoutSec 20 | Out-Null } catch {}
        Start-Sleep -Milliseconds 800
        $ok = $false
        try {
            $st = Invoke-RestMethod -Uri "$base/api/status" -TimeoutSec 8
            if ($st.repeat_running) { $ok = $true }
        } catch {}
        if ($ok) {
            $script:autoOn = $true
            $btnAuto.Text = "停止自动"
            $btnAuto.BackColor = [System.Drawing.Color]::FromArgb(46,204,113)
            if ($emo) { $status.Text = "自动发表情中" } else { $status.Text = "自动发文字中" }
        } else {
            $status.Text = "启动失败"
        }
    } else {
        try { Invoke-RestMethod -Uri "$base/api/repeat/stop" -Method Post -Body "{}" -ContentType "application/json" -TimeoutSec 10 | Out-Null } catch {}
        $script:autoOn = $false
        $btnAuto.Text = "自动发送"
        $btnAuto.BackColor = [System.Drawing.Color]::FromArgb(30,34,43)
        $status.Text = "已停止"
    }
})

$input.Add_KeyDown({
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
        $st = Invoke-RestMethod -Uri "$base/api/status" -TimeoutSec 3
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

$form.Add_Shown({ $input.Focus() })
[System.Windows.Forms.Application]::Run($form)
