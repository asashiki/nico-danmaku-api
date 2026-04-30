$base = "http://127.0.0.1:9321"
Write-Host "Health:"
Invoke-RestMethod "$base/health"
Write-Host "`nSearch episodes:"
Invoke-RestMethod "$base/api/v2/search/episodes?keyword=%E8%B2%A0%E3%81%91%E3%83%92%E3%83%AD%E3%82%A4%E3%83%B3%E3%81%8C%E5%A4%9A%E3%81%99%E3%81%8E%E3%82%8B%EF%BC%81%2002" | ConvertTo-Json -Depth 8
Write-Host "`nDirect XML by URL:"
Invoke-WebRequest "$base/api/v2/comment?url=https://www.nicovideo.jp/watch/so46209323&format=xml" -OutFile "so46209323.from_api.xml"
Write-Host "saved so46209323.from_api.xml"
