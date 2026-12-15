# Sprintdeck: pages

Planning poker rooms (dbqm45/sprintdeck). Labels as the English interface writes them.

| Address | What is on it |
|---|---|
| `/` (start page) | heading "Start a room"; field "Room title"; field "Your name"; deck choice "Fibonacci" or "Risk"; button "Create room"; field "Join" (placeholder "Paste a room link or code") with button "Join"; link "Simulator" |
| `/r/<room>` (room) | the host link notice "Save your host link" with buttons "Copy host link" and "I've saved it"; button "Copy link" (then "Link copied"); link "Summary"; field "New item" with button "Add"; button "Start voting"; cards as buttons with their values ("1", "2", "3", "5", "8", ...); "<n> of <total>" votes, "Waiting for <names>", "Everyone has voted"; button "Reveal cards"; after reveal the consensus state, "Insufficient data", buttons "Re-vote" and "Skip item", field "Decision note (optional)", button "Confirm <card>"; "Item <n> of <count> · Round <r>"; "Estimated: <card>", "Skipped"; "Every item is estimated or skipped." with button "End session"; the session card "<estimated> of <total> estimated · <n> skipped" |
| `/r/<room>` (joining) | "You're invited to"; field "Your name"; "Join as" with "Voter" or "Observer"; button "Join room"; for an observer "You're observing — you don't vote." |
| `/r/<unknown>` | "This room doesn't exist"; link "Back to start" |

A pasted text that is not a room link shows "That doesn't look like a room link."
