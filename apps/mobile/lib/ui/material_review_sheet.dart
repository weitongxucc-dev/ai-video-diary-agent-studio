import 'package:flutter/material.dart';
import '../data/command_controller.dart';
import '../data/command_draft.dart';
import '../data/local_media_draft.dart';
import '../data/mobile_transfer.dart';
import '../data/transfer_controller.dart';
import 'transfer_status_list.dart';
import 'companion_surfaces.dart';

class MaterialReviewSheet extends StatelessWidget {
  const MaterialReviewSheet({
    super.key,
    required this.files,
    required this.notes,
    required this.hasConnection,
    required this.onNotesChanged,
    required this.commands,
    required this.onCommand,
    this.transfers,
  });
  final TransferController? transfers;
  final CommandController commands;
  final VoidCallback onCommand;
  final List<DraftVideo> files;
  final TextEditingController notes;
  final bool hasConnection;
  final ValueChanged<String> onNotesChanged;
  @override
  Widget build(BuildContext context) {
    final List<TransferDraft> batch = hasConnection
        ? transfers?.batchFor(files, notes.text) ?? const []
        : const [];
    final sent = batch
        .where((draft) => draft.receipt?.state == 'completed')
        .length;
    final done =
        sent > 0 &&
        sent == batch.length &&
        sent == files.length &&
        transfers?.error == null &&
        transfers?.busy == false;
    final repeatedAsset =
        done &&
        batch.map((item) => item.receipt!.assetId).toSet().length != sent;
    final blocked = commands.videoBlockReason;
    return Padding(
      padding: EdgeInsets.fromLTRB(
        22,
        12,
        22,
        22 +
            MediaQuery.viewInsetsOf(context).bottom +
            MediaQuery.paddingOf(context).bottom,
      ),
      child: SingleChildScrollView(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          mainAxisSize: MainAxisSize.min,
          children: [
            Row(
              children: [
                Expanded(
                  child: Text(
                    done ? '$sent 段视频已传到电脑' : '确认素材与说明',
                    style: TextStyle(fontSize: 20, fontWeight: FontWeight.w500),
                  ),
                ),
                IconButton(
                  tooltip: '关闭素材说明',
                  onPressed: () => Navigator.pop(context),
                  icon: const Icon(Icons.close, size: 20),
                ),
              ],
            ),
            const SizedBox(height: 12),
            if (done) ...[
              if (sent > CommandDraft.maxVideos)
                const Text('每次剪辑最多可选 ${CommandDraft.maxVideos} 段视频，请返回首页调整选择。')
              else if (repeatedAsset)
                const Text('多段视频对应电脑里的同一份素材。请返回首页移除重复项，再开始剪辑。')
              else ...[
                Text(blocked ?? '下一步核对视频、输入剪辑要求，点发送后电脑才会开始。'),
                const SizedBox(height: 16),
                FilledButton.icon(
                  onPressed: () {
                    if (blocked != null) {
                      if (commands.store.session != null) onCommand();
                      return;
                    }
                    if (commands.attachVideos(batch)) {
                      onCommand();
                    } else {
                      ScaffoldMessenger.of(context).showSnackBar(
                        const SnackBar(content: Text('无法核对这批视频，请检查连接和发送记录。')),
                      );
                    }
                  },
                  icon: const Icon(Icons.chat_bubble_outline),
                  label: Text(blocked == null ? '用这 $sent 段开始剪辑' : '查看原对话'),
                ),
              ],
              const SizedBox(height: 12),
            ] else if (batch.isEmpty) ...[
              Container(
                padding: const EdgeInsets.all(15),
                decoration: BoxDecoration(
                  color: const Color(0xfff0f3fa),
                  borderRadius: BorderRadius.circular(17),
                ),
                child: Row(
                  children: [
                    Image.asset(
                      'assets/images/mini-host.png',
                      width: 34,
                      height: 46,
                      excludeFromSemantics: true,
                    ),
                    const SizedBox(width: 12),
                    Expanded(
                      child: Text(
                        !hasConnection
                            ? '素材保存在手机，连接后再交给曜核'
                            : '发送后视频会放入电脑素材库。剪辑要求请在对话里发送。',
                        style: const TextStyle(
                          fontSize: 13,
                          color: Color(0xff697183),
                          height: 1.6,
                        ),
                      ),
                    ),
                  ],
                ),
              ),
              const SizedBox(height: 16),
              ...files.map(
                (file) => Padding(
                  padding: const EdgeInsets.symmetric(vertical: 9),
                  child: Row(
                    children: [
                      const Icon(
                        Icons.movie_outlined,
                        size: 19,
                        color: Color(0xff6c86bd),
                      ),
                      const SizedBox(width: 10),
                      Expanded(
                        child: Text(
                          file.name,
                          maxLines: 2,
                          overflow: TextOverflow.ellipsis,
                          style: const TextStyle(fontSize: 13),
                        ),
                      ),
                      const SizedBox(width: 10),
                      Text(
                        formatMediaSize(file.size),
                        style: const TextStyle(
                          fontSize: 12,
                          color: Color(0xff697183),
                        ),
                      ),
                    ],
                  ),
                ),
              ),
              const SizedBox(height: 18),
              const Text('素材说明', style: TextStyle(fontSize: 14)),
              const SizedBox(height: 10),
              TextField(
                controller: notes,
                enabled:
                    !(transfers?.busy ?? false) &&
                    !(transfers?.restoring ?? false),
                onChanged: onNotesChanged,
                maxLines: 3,
                decoration: const InputDecoration(hintText: '选填，仅随素材保存，不会开始剪辑'),
              ),
              const SizedBox(height: 16),
              const Text(
                '原视频会保留在手机上。',
                style: TextStyle(
                  fontSize: 13,
                  color: Color(0xff697183),
                  height: 1.7,
                ),
              ),
            ],
            if (transfers != null) ...[
              if (sent > 0 && !done) Text('已入库 $sent / ${batch.length} 段'),
              const SizedBox(height: 16),
              TransferStatusList(controller: transfers!, batch: batch),
              const SizedBox(height: 12),
              if (batch.isEmpty ||
                  batch.any((draft) => draft.receipt?.state == 'cancelled'))
                FilledButton.icon(
                  onPressed:
                      !hasConnection ||
                          files.isEmpty ||
                          transfers!.busy ||
                          transfers!.restoring
                      ? null
                      : () => transfers!.prepareAndSend(files, notes.text),
                  icon: const Icon(Icons.upload_outlined),
                  label: const Text('发送给电脑'),
                ),
            ],
            const SizedBox(height: 20),
            OutlinedButton(
              onPressed: () => Navigator.pop(context),
              child: const Text('返回首页'),
            ),
          ],
        ),
      ),
    );
  }
}
