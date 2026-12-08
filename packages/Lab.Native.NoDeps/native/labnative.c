#include "../../native/lab.h"
/* Same exported symbol and file name as Lab.Native; different bytes. */
LAB_EXPORT const char* lab_native_variant(void) { return LAB_VARIANT("Lab.Native.NoDeps"); }
