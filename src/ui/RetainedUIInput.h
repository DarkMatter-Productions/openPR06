// Copyright (C) 2026 DarkMatter Productions. GPL-3.0-or-later.
#pragma once

// The payload of an SE_RETAINED_UI event. Standalone so the platform event
// queues can read it without the rest of RetainedUI.h.
struct retainedUIInput_t {
	enum kind_t : int { KEY, POINTER, POINTER_BUTTON, FOCUS, POINTER_LEAVE, CANCEL } kind = KEY;
	int source = 0, key = 0;
	int down = 0, repeated = 0;
	float x = 0, y = 0;
};
