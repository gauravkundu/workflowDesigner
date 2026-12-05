# A small Windows Forms app for trying the Workflow Designer without QAC or VPN.
# It imitates the QAC Analysis tab: a toolchain drop-down, Available/Active component
# lists with a ">" button, a check box, a text box and a Save button.
#
#   powershell -ExecutionPolicy Bypass -File examples\demo_app.ps1
#
# Windows Forms exposes each control's Name as its UI Automation id.
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

$form = New-Object System.Windows.Forms.Form
$form.Text = "Workflow Demo App"
$form.Name = "DemoForm"
$form.Size = New-Object System.Drawing.Size(640, 420)
$form.StartPosition = "CenterScreen"
$form.Font = New-Object System.Drawing.Font("Segoe UI", 10)

function Add-Control($ctl, $name, $x, $y, $w, $h) {
    $ctl.Name = $name
    $ctl.Location = New-Object System.Drawing.Point($x, $y)
    $ctl.Size = New-Object System.Drawing.Size($w, $h)
    $form.Controls.Add($ctl)
    return $ctl
}

$lbl = Add-Control (New-Object System.Windows.Forms.Label) "projectLabel" 20 20 120 24
$lbl.Text = "Project name:"
$name = Add-Control (New-Object System.Windows.Forms.TextBox) "projectNameBox" 150 18 300 26
$name.AccessibleName = "Project name"

$tl = Add-Control (New-Object System.Windows.Forms.Label) "toolchainLabel" 20 60 120 24
$tl.Text = "Toolchain:"
$combo = Add-Control (New-Object System.Windows.Forms.ComboBox) "toolchainCombo" 150 58 300 26
$combo.DropDownStyle = "DropDownList"
$combo.AccessibleName = "Toolchain"
$combo.Items.AddRange(@("C", "C++", "Rust", "Whole Project Components"))
$combo.SelectedIndex = 0

$al = Add-Control (New-Object System.Windows.Forms.Label) "availableLabel" 20 100 200 24
$al.Text = "Available Components"
$avail = Add-Control (New-Object System.Windows.Forms.ListBox) "availableList" 20 126 220 140
$avail.AccessibleName = "Available Components"
$sl = Add-Control (New-Object System.Windows.Forms.Label) "activeLabel" 320 100 200 24
$sl.Text = "Active Components"
$active = Add-Control (New-Object System.Windows.Forms.ListBox) "activeList" 320 126 220 140
$active.AccessibleName = "Active Components"
[void]$active.Items.Add("qac 3.1.0")

$components = @{
    "C" = @("namecheck 1.4.0"); "C++" = @("qacpp 6.1.0", "namecheck 1.4.0"); "Rust" = @("qarust 1.2.0");
    "Whole Project Components" = @("dataflow 2.7.0", "mta 2.3.0", "rcma 3.0.1")
}
function Show-Available {
    $avail.Items.Clear()
    foreach ($c in $components[$combo.SelectedItem]) {
        if (-not $active.Items.Contains($c)) { [void]$avail.Items.Add($c) }
    }
}
$combo.Add_SelectedIndexChanged({ Show-Available })
Show-Available

$add = Add-Control (New-Object System.Windows.Forms.Button) "addComponentButton" 255 170 50 32
$add.Text = ">"
$add.AccessibleName = "Add component"
$add.Add_Click({
    if ($avail.SelectedItem) { [void]$active.Items.Add($avail.SelectedItem); $avail.Items.Remove($avail.SelectedItem) }
})

$chk = Add-Control (New-Object System.Windows.Forms.CheckBox) "rebuildCheck" 20 280 300 26
$chk.Text = "Rebuild after saving"

$save = Add-Control (New-Object System.Windows.Forms.Button) "saveButton" 340 320 90 32
$save.Text = "Save"
$save.Enabled = $false
$close = Add-Control (New-Object System.Windows.Forms.Button) "closeButton" 440 320 90 32
$close.Text = "Close"
$close.Add_Click({ $form.Close() })

$status = Add-Control (New-Object System.Windows.Forms.Label) "statusLabel" 20 326 300 24
$status.Text = "Not saved"
$name.Add_TextChanged({ $save.Enabled = ($name.Text.Trim().Length -gt 0) })
$save.Add_Click({ $status.Text = "Saved " + $name.Text + " with " + $active.Items.Count + " components" })

[void]$form.ShowDialog()
