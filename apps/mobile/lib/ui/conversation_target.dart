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
    final member = session.name?.trim();
    final address = Uri.parse(session.address).authority;
    final taskId = commands.draft.taskId;
    final from = commands.homeOrigin;
    final title = taskId == null
        ? (from == null ? '新创作' : '创作对话')
        : commands.tasks[taskId] ?? '原作品不可用';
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
            if (session.address != commands.store.session?.address ||
                session.deviceId != commands.store.session?.deviceId ||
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
              enabled: commands.canSelect(id),
              onTap: () {
                if (id != taskId ||
                    commands.targetChanged ||
                    !commands.loaded ||
                    commands.historyError != null) {
                  commands.select(id);
                }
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
                      title: const Text('连接详情'),
                      subtitle: Text(address),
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
                    if (!commands.locked && commands.draft.videos.isNotEmpty)
                      const Padding(
                        padding: EdgeInsets.all(12),
                        child: Text('已选视频用于新创作。切换作品前，请先移除输入框里的视频。'),
                      ),
                    option(
                      null,
                      commands.targetChanged
                          ? '重新选择首页对话'
                          : from != null
                          ? '继续当前对话'
                          : taskId != null
                          ? '回到首页对话'
                          : '新创作',
                    ),
                    if (from != null && !commands.targetChanged)
                      ListTile(
                        leading: const Icon(Icons.add_comment_outlined),
                        title: const Text('另开新创作'),
                        subtitle: const Text('保留草稿和已选视频，不带入之前的对话。'),
                        enabled: commands.canOpenHome(from),
                        onTap: () {
                          Navigator.pop(context);
                          commands.openHome(from);
                        },
                      ),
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
              commands.store.connected ? '电脑已连接' : '电脑未连接',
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
