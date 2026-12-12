import 'package:flutter/material.dart';
import '../data/command_controller.dart';
import 'companion_surfaces.dart';

class CommandEntry extends StatelessWidget {
  const CommandEntry({super.key, required this.commands, required this.onOpen});
  final CommandController commands;
  final VoidCallback onOpen;

  @override
  Widget build(BuildContext context) => Semantics(
    button: true,
    hint: '打开创作对话',
    child: Material(
      color: Colors.white,
      borderRadius: BorderRadius.circular(26),
      clipBehavior: Clip.antiAlias,
      child: InkWell(
        onTap: onOpen,
        child: Padding(
          padding: const EdgeInsets.fromLTRB(18, 12, 12, 12),
          child: Row(
            children: [
              Expanded(
                child: ListenableBuilder(
                  listenable: commands,
                  builder: (context, _) {
                    final draft = commands.draft;
                    final summary = draft.message.trim();
                    return Text(
                      commands.busy
                          ? '正在联系主机…'
                          : draft.requestId != null
                          ? '查看上次对话'
                          : summary.isEmpty
                          ? '告诉曜核，你想怎么剪…'
                          : summary,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(
                        fontSize: 16,
                        color: summary.isEmpty ? const Color(0xff636d83) : ink,
                      ),
                    );
                  },
                ),
              ),
              const SizedBox(width: 10),
              const CircleAvatar(
                backgroundColor: blue,
                radius: 20,
                child: Icon(Icons.arrow_upward_rounded, color: Colors.white),
              ),
            ],
          ),
        ),
      ),
    ),
  );
}
