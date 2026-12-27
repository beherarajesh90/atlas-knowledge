# Writes handbook.md into Microsoft Word and exports it as a PDF, to give the passage matching a
# file from a word processor. Needs Word. Run from anywhere: powershell -File word_pdf.ps1
$here = $PSScriptRoot
$blocks = ([IO.File]::ReadAllText("$here\handbook.md") -replace "`r`n", "`n").Trim() -split "`n`n"
$word = New-Object -ComObject Word.Application
$word.Visible = $false
try {
    $doc = $word.Documents.Add()
    $section = $doc.Sections.Item(1)
    $section.Headers.Item(1).Range.Text = "Lanternfield Observatory, internal"
    $null = $section.Footers.Item(1).PageNumbers.Add(1)
    $at = $word.Selection
    foreach ($block in $blocks) {
        $style = -1  # Normal
        $text = $block
        if ($block.StartsWith("## ")) { $style = -3; $text = $block.Substring(3) }
        elseif ($block.StartsWith("# ")) { $style = -2; $text = $block.Substring(2) }
        $at.Style = $doc.Styles.Item($style)
        # Line breaks inside a block stay line breaks, as in the table of figures.
        $at.TypeText($text.Replace("`n", [string][char]11))
        $at.TypeParagraph()
    }
    $doc.ExportAsFixedFormat("$here\corpus\handbook-word.pdf", 17)
    $doc.Close($false)
}
finally {
    $word.Quit()
}
