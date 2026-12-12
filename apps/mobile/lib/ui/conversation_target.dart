import 'package:flutter/material.dart';
import '../data/command_controller.dart';
import 'companion_surfaces.dart';

class ConversationTarget extends StatelessWidget {
  const ConversationTarget({
    super.key,
    required this.commands,
    required this.onConnect,
  });
  final CommandController commands;
  final VoidCallback onConnect;

  @override
  Widget build(BuildContext context) {
    final session = commands.store.session!;
    final workspace = session.workspaceId;
    final shortName = workspace.length > 16
        ? '${workspace.substring(0, 8)}…${workspace.substring(workspace.length - 4)}'
        : workspace;
    final member = session.name?.trim();
    final address = Uri.parse(session.address).authority;
    final taskId = commands.draft.taskId;
    final title = taskId == null ? '新创作' : commands.tasks[taskId] ?? '原作品不可用';
    return InkWell(
      onTap: () => showModalBottomSheet<void>(
        context: context,
        useSafeArea: true,
        isScrollControlled: true,
        backgroundColor: Colors.white,
        showDragHandle: true,
        builder: (context) => ListenableBuilder(
          listenable: commands,
          builder: (context, _) {
            if (session.deviceId != commands.store.session?.deviceId ||
                session.workspaceId != commands.store.session?.workspaceId ||
                session.memberId != commands.store.session?.memberId) {
              return const Padding(
                padding: EdgeInsets.all(20),
                child: Text('连接已变更，请返回对话。'),
              );
            }
            Widget option(String? id, String name) => ListTile(
              leading: Icon(
                id == null ? Icons.chat_bubble_outline : Icons.movie_outlined,
              ),
              title: Text(name),
              selected: id == taskId,
              trailing: id == taskId ? const Icon(Icons.check_rounded) : null,
              enabled: !commands.locked,
              onTap: () {
                commands.select(id);
                Navigator.pop(context);
              },
            );
            return SafeArea(
              child: ConstrainedBox(
                constraints: BoxConstraints(
                  maxHeight: MediaQuery.sizeOf(context).height * .75,
                ),
                child: ListView(
                  shrinkWrap: true,
                  padding: const EdgeInsets.fromLTRB(12, 0, 12, 16),
                  children: [
                    ExpansionTile(
                      leading: const Icon(Icons.computer_rounded, color: blue),
                      title: Text(address),
                      subtitle: Text('工作区  $shortName'),
                      children: [
                        ListTile(
                          title: SelectableText(
                            '设备标识  ${session.deviceId}\n工作区标识  $workspace',
                          ),
                        ),
                        TextButton(
                          onPressed: commands.locked
                              ? null
                              : () {
                                  Navigator.pop(context);
                                  onConnect();
                                },
                          child: const Text('连接其他电脑'),
                        ),
                      ],
                    ),
                    if (commands.locked)
                      const Padding(
                        padding: EdgeInsets.all(12),
                        child: Text('等原请求确认后再切换目标。'),
                      ),
                    option(null, '新创作'),
                    const Padding(
                      padding: EdgeInsets.fromLTRB(16, 16, 16, 6),
                      child: Text(
                        '指定已有作品',
                        style: TextStyle(fontWeight: FontWeight.w600),
                      ),
                    ),
                    if (commands.tasks.isEmpty)
                      const ListTile(title: Text('暂无可选作品')),
                    for (final entry in commands.tasks.entries)
                      option(entry.key, entry.value),
                  ],
                ),
              ),
            );
          },
        ),
      ),
      borderRadius: BorderRadius.circular(12),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Flexible(
                child: Text(
                  title,
                  style: const TextStyle(
                    fontSize: 18,
                    fontWeight: FontWeight.w600,
                  ),
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                ),
              ),
              const Icon(Icons.expand_more_rounded, size: 20),
            ],
          ),
          Text(
            [
              if (member != null && member.isNotEmpty) member,
              address,
              '工作区 $shortName',
            ].join(' · '),
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            style: const TextStyle(fontSize: 12, color: Color(0xff5f6a80)),
          ),
        ],
      ),
    );
  }
}
