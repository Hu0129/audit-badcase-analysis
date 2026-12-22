$ErrorActionPreference = 'Stop'

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

function Get-UiText([string]$escaped) {
    [System.Text.RegularExpressions.Regex]::Unescape($escaped)
}

$variableName = 'AZ_CACHE_BEARER_TOKEN'
$form = New-Object System.Windows.Forms.Form
$form.Text = Get-UiText '\u914D\u7F6E\u7F13\u5B58\u63A5\u53E3\u4EE4\u724C'
$form.StartPosition = 'CenterScreen'
$form.ClientSize = New-Object System.Drawing.Size(520, 260)
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false
$form.MinimizeBox = $false
$form.TopMost = $true

$label = New-Object System.Windows.Forms.Label
$label.Location = New-Object System.Drawing.Point(20, 18)
$label.Size = New-Object System.Drawing.Size(480, 38)
$label.Text = Get-UiText '\u8BF7\u7C98\u8D34\u7ECF\u6388\u6743\u7684 Bearer token\uFF08\u53EA\u7C98\u8D34\u4EE4\u724C\u672C\u4F53\uFF0C\u4E0D\u8981\u5305\u542B Bearer \u524D\u7F00\uFF09\uFF1A'
$form.Controls.Add($label)

$tokenBox = New-Object System.Windows.Forms.TextBox
$tokenBox.Location = New-Object System.Drawing.Point(20, 62)
$tokenBox.Size = New-Object System.Drawing.Size(480, 26)
$tokenBox.UseSystemPasswordChar = $true
$form.Controls.Add($tokenBox)

$showToken = New-Object System.Windows.Forms.CheckBox
$showToken.Location = New-Object System.Drawing.Point(20, 96)
$showToken.Size = New-Object System.Drawing.Size(120, 24)
$showToken.Text = Get-UiText '\u663E\u793A\u4EE4\u724C'
$showToken.Add_CheckedChanged({
    $tokenBox.UseSystemPasswordChar = -not $showToken.Checked
})
$form.Controls.Add($showToken)

$note = New-Object System.Windows.Forms.Label
$note.Location = New-Object System.Drawing.Point(20, 126)
$note.Size = New-Object System.Drawing.Size(480, 68)
$note.Text = Get-UiText '\u4FDD\u5B58\u5230\u5F53\u524D Windows \u7528\u6237\u73AF\u5883\u53D8\u91CF\uFF08\u975E\u52A0\u5BC6\u4FDD\u9669\u5E93\uFF1B\u4EC5\u5728\u53D7\u4FE1\u4EFB\u7684\u4E2A\u4EBA\u7535\u8111\u4F7F\u7528\uFF09\u3002\u4E0D\u4F1A\u5199\u5165\u811A\u672C\u6216\u65E5\u5FD7\uFF0C\u4E5F\u4E0D\u4F1A\u81EA\u52A8\u8C03\u7528\u63A5\u53E3\uFF1B\u4FDD\u5B58\u540E\u91CD\u542F Codex\u3002'
$form.Controls.Add($note)

$saveButton = New-Object System.Windows.Forms.Button
$saveButton.Location = New-Object System.Drawing.Point(310, 215)
$saveButton.Size = New-Object System.Drawing.Size(90, 30)
$saveButton.Text = Get-UiText '\u4FDD\u5B58'
$saveButton.Add_Click({
    $token = $tokenBox.Text.Trim()
    if (-not $token) {
        [void][System.Windows.Forms.MessageBox]::Show(
            $form,
            (Get-UiText '\u8BF7\u5148\u7C98\u8D34 token\u3002'),
            $form.Text,
            [System.Windows.Forms.MessageBoxButtons]::OK,
            [System.Windows.Forms.MessageBoxIcon]::Warning
        )
        return
    }
    if ($token -match '^(?i:Bearer)\s+' -or $token -notmatch '^[A-Za-z0-9._~+/-]+=*$' -or $token.Length -gt 8192) {
        [void][System.Windows.Forms.MessageBox]::Show(
            $form,
            (Get-UiText '\u4EE4\u724C\u683C\u5F0F\u4E0D\u7B26\u5408\u8981\u6C42\u3002\u8BF7\u53EA\u7C98\u8D34 token \u672C\u4F53\uFF0C\u4E0D\u8981\u5E26 Bearer \u524D\u7F00\u3002'),
            $form.Text,
            [System.Windows.Forms.MessageBoxButtons]::OK,
            [System.Windows.Forms.MessageBoxIcon]::Warning
        )
        return
    }

    $existing = [Environment]::GetEnvironmentVariable($variableName, [EnvironmentVariableTarget]::User)
    if ($existing) {
        $answer = [System.Windows.Forms.MessageBox]::Show(
            $form,
            (Get-UiText '\u5DF2\u5B58\u5728\u7528\u6237\u7EA7 token\u3002\u8981\u66FF\u6362\u5417\uFF1F'),
            $form.Text,
            [System.Windows.Forms.MessageBoxButtons]::YesNo,
            [System.Windows.Forms.MessageBoxIcon]::Question
        )
        if ($answer -ne [System.Windows.Forms.DialogResult]::Yes) {
            $tokenBox.Clear()
            return
        }
    }

    try {
        [Environment]::SetEnvironmentVariable($variableName, $token, [EnvironmentVariableTarget]::User)
        $tokenBox.Clear()
        [void][System.Windows.Forms.MessageBox]::Show(
            $form,
            (Get-UiText '\u5DF2\u4FDD\u5B58\u3002\u8BF7\u5B8C\u5168\u9000\u51FA\u5E76\u91CD\u65B0\u6253\u5F00 Codex \u540E\u518D\u4F7F\u7528\u3002'),
            $form.Text,
            [System.Windows.Forms.MessageBoxButtons]::OK,
            [System.Windows.Forms.MessageBoxIcon]::Information
        )
        $form.Close()
    }
    catch {
        $tokenBox.Clear()
        [void][System.Windows.Forms.MessageBox]::Show(
            $form,
            (Get-UiText '\u4FDD\u5B58\u5931\u8D25\u3002\u8BF7\u68C0\u67E5 Windows \u7528\u6237\u73AF\u5883\u53D8\u91CF\u6743\u9650\u3002'),
            $form.Text,
            [System.Windows.Forms.MessageBoxButtons]::OK,
            [System.Windows.Forms.MessageBoxIcon]::Error
        )
    }
})
$form.Controls.Add($saveButton)

$cancelButton = New-Object System.Windows.Forms.Button
$cancelButton.Location = New-Object System.Drawing.Point(410, 215)
$cancelButton.Size = New-Object System.Drawing.Size(90, 30)
$cancelButton.Text = Get-UiText '\u53D6\u6D88'
$cancelButton.DialogResult = [System.Windows.Forms.DialogResult]::Cancel
$form.Controls.Add($cancelButton)
$form.AcceptButton = $saveButton
$form.CancelButton = $cancelButton

[void]$form.ShowDialog()
$form.Dispose()
