#include "lab.h"
/* Track B per-RID packages (Lab.Native.<rid>): same export, distinct bytes from Lab.Native. */
LAB_EXPORT const char* lab_native_variant(void) { return LAB_VARIANT("Lab.Native.<rid>"); }
