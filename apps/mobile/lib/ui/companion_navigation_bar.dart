import 'package:flutter/material.dart';
import 'companion_surfaces.dart';

class CompanionNavigationBar extends StatelessWidget {
  const CompanionNavigationBar({
    super.key,
    required this.index,
    required this.onSelected,
  });
  final int index;
  final ValueChanged<int> onSelected;
  static const labels = ['首页', '进度', '我的'];
  static const icons = [
    Icons.home_outlined,
    Icons.schedule_outlined,
    Icons.person_outline,
  ];
  @override
  Widget build(BuildContext context) {
    return SafeArea(
      top: false,
      child: Padding(
        padding: const EdgeInsets.fromLTRB(24, 8, 24, 12),
        child: Center(
          heightFactor: 1,
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 320),
            child: Container(
              height: 64,
              padding: const EdgeInsets.all(7),
              decoration: BoxDecoration(
                color: const Color(0xfffefeff),
                borderRadius: BorderRadius.circular(36),
                border: Border.all(color: const Color(0xffe6eaf6), width: .8),
                boxShadow: [
                  BoxShadow(
                    color: const Color(0xff8996b4).withValues(alpha: .065),
                    blurRadius: 20,
                    offset: const Offset(0, 5),
                  ),
                ],
              ),
              child: Row(
                children: List.generate(labels.length, (item) {
                  final selected = item == index;
                  final foreground = selected
                      ? Colors.white
                      : const Color(0xff5c616c);
                  return Expanded(
                    child: Semantics(
                      container: true,
                      button: true,
                      selected: selected,
                      label: labels[item],
                      onTap: () => onSelected(item),
                      child: ExcludeSemantics(
                        child: Material(
                          color: selected ? blue : Colors.transparent,
                          animationDuration: Duration.zero,
                          shape: const StadiumBorder(),
                          clipBehavior: Clip.antiAlias,
                          child: InkWell(
                            onTap: () => onSelected(item),
                            customBorder: const StadiumBorder(),
                            child: Center(
                              child: FittedBox(
                                fit: BoxFit.scaleDown,
                                child: Row(
                                  mainAxisSize: MainAxisSize.min,
                                  children: [
                                    Icon(
                                      selected && item == 0
                                          ? Icons.home_rounded
                                          : icons[item],
                                      size: 20,
                                      color: foreground,
                                    ),
                                    const SizedBox(width: 5),
                                    Text(
                                      labels[item],
                                      maxLines: 1,
                                      style: TextStyle(
                                        fontSize: 14,
                                        color: foreground,
                                      ),
                                    ),
                                  ],
                                ),
                              ),
                            ),
                          ),
                        ),
                      ),
                    ),
                  );
                }),
              ),
            ),
          ),
        ),
      ),
    );
  }
}
