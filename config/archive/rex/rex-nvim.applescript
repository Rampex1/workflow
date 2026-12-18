-- "Rex nvim.app": macOS hands it files you click or open; it opens them in nvim in Rex (via rex-open).
on open theFiles
	set args to ""
	repeat with f in theFiles
		set args to args & " " & quoted form of POSIX path of f
	end repeat
	do shell script quoted form of (POSIX path of (path to home folder) & "Documents/GitHub/workflow/config/rex/rex-open") & args & " > /dev/null 2>&1 &"
end open
