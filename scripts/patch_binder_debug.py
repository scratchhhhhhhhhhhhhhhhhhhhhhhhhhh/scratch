"""Patch binder.c with debug printk statements for CI diagnosis."""
import sys

path = 'drivers/android/binder.c'
src = open(path).read()

# Add printk at start of binder_init
src = src.replace(
    'static int __init binder_init(void)\n{\n\tint ret;',
    'static int __init binder_init(void)\n{\n\tint ret;\n\tprintk(KERN_INFO "BINDER_DBG: binder_init entered\\n");'
)

# Add printk after binder_alloc_shrinker_init
src = src.replace(
    'ret = binder_alloc_shrinker_init();\n\tif (ret)\n\t\treturn ret;',
    'ret = binder_alloc_shrinker_init();\n\tprintk(KERN_INFO "BINDER_DBG: shrinker ret=%d\\n", ret);\n\tif (ret)\n\t\treturn ret;'
)

# Add printk before init_binder_device call
src = src.replace(
    'while ((device_name = strsep(&device_tmp, ","))) {\n\t\t\tret = init_binder_device(device_name);',
    'while ((device_name = strsep(&device_tmp, ","))) {\n\t\t\tprintk(KERN_INFO "BINDER_DBG: init_binder_device(%s)\\n", device_name);\n\t\t\tret = init_binder_device(device_name);'
)

# Add printk after misc_register in init_binder_device
src = src.replace(
    'ret = misc_register(&binder_device->miscdev);\n\tif (ret < 0) {',
    'ret = misc_register(&binder_device->miscdev);\n\tprintk(KERN_INFO "BINDER_DBG: misc_register ret=%d name=%s\\n", ret, name);\n\tif (ret < 0) {'
)

open(path, 'w').write(src)
print("Patched binder.c with debug printk")
