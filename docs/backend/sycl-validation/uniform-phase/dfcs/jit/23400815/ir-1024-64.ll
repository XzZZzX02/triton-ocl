;---------------- Begin AdaptiveCpp IR dump --------------
; AdaptiveCpp SSCP S2 IR dump; Compiling kernels: <Kernel:_Z18__acpp_sscp_kernelIN7hipsycl4glue15__sscp_dispatch18basic_parallel_forINS0_4sycl6detail7kernels15fill_kernel_usmIfEELi1EEEEvRKT_>, stage: final
source_filename = "/public/home/dtune/zzx/triton/gap-validation/next/uniform-dfcs.hjWXKt/tile-1024/pairs/masked-full//main.cpp"
target datalayout = "e-p:64:64-p1:64:64-p2:32:32-p3:32:32-p4:64:64-p5:32:32-p6:32:32-p7:160:256:256:32-p8:128:128-i64:64-v16:16-v24:32-v32:32-v48:64-v96:128-v192:256-v256:256-v512:512-v1024:1024-v2048:2048-n32:64-S32-A5-G1-ni:7:8"
target triple = "amdgcn-amd-amdhsa"

; Function Attrs: mustprogress nocallback nofree nosync nounwind willreturn memory(inaccessiblemem: readwrite)
declare void @llvm.assume(i1 noundef) #0

declare hidden i64 @__ockl_get_local_id(i32 noundef) local_unnamed_addr #1

declare hidden i64 @__ockl_get_group_id(i32 noundef) local_unnamed_addr #1

; Function Attrs: nounwind
define amdgpu_kernel void @_Z18__acpp_sscp_kernelIN7hipsycl4glue15__sscp_dispatch18basic_parallel_forINS0_4sycl6detail7kernels15fill_kernel_usmIfEELi1EEEEvRKT_(ptr addrspace(1) noalias nocapture writeonly %0, float %1, i64 %2) #2 {
  call void @llvm.experimental.noalias.scope.decl(metadata !16)
  %4 = call i64 @__ockl_get_group_id(i32 noundef 0) #4, !noalias !16
  %5 = icmp ult i64 %4, 16777215
  call void @llvm.assume(i1 %5), !noalias !16
  %6 = shl nuw nsw i64 %4, 7
  %7 = call i64 @__ockl_get_local_id(i32 noundef 0) #4, !noalias !16
  %8 = icmp ult i64 %7, 128
  call void @llvm.assume(i1 %8), !noalias !16
  %9 = or disjoint i64 %7, %6
  %.not.i = icmp ult i64 %9, %2
  %.not.fr.i = freeze i1 %.not.i
  br i1 %.not.fr.i, label %.critedge.critedge.i, label %_Z18__acpp_sscp_kernelIN7hipsycl4glue15__sscp_dispatch18basic_parallel_forINS0_4sycl6detail7kernels15fill_kernel_usmIfEELi1EEEEvRKT_.old.exit

.critedge.critedge.i:                             ; preds = %3
  %10 = addrspacecast ptr addrspace(1) %0 to ptr
  %11 = getelementptr inbounds float, ptr %10, i64 %9
  store float %1, ptr %11, align 4, !tbaa !19, !alias.scope !16
  br label %_Z18__acpp_sscp_kernelIN7hipsycl4glue15__sscp_dispatch18basic_parallel_forINS0_4sycl6detail7kernels15fill_kernel_usmIfEELi1EEEEvRKT_.old.exit

_Z18__acpp_sscp_kernelIN7hipsycl4glue15__sscp_dispatch18basic_parallel_forINS0_4sycl6detail7kernels15fill_kernel_usmIfEELi1EEEEvRKT_.old.exit: ; preds = %3, %.critedge.critedge.i
  ret void
}

; Function Attrs: nocallback nofree nosync nounwind willreturn memory(inaccessiblemem: readwrite)
declare void @llvm.experimental.noalias.scope.decl(metadata) #3

attributes #0 = { mustprogress nocallback nofree nosync nounwind willreturn memory(inaccessiblemem: readwrite) }
attributes #1 = { "no-trapping-math"="true" "stack-protector-buffer-size"="8" }
attributes #2 = { nounwind "amdgpu-flat-work-group-size"="128,128" }
attributes #3 = { nocallback nofree nosync nounwind willreturn memory(inaccessiblemem: readwrite) }
attributes #4 = { nounwind }

!llvm.module.flags = !{!0, !1, !2, !3, !4}
!llvm.ident = !{!5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5}
!hipsycl.sscp.annotations = !{!6, !7, !8, !9, !10, !11, !12, !13, !14, !15}

!0 = !{i32 1, !"wchar_size", i32 4}
!1 = !{i32 7, !"uwtable", i32 2}
!2 = !{i32 4, !"amdgpu_hostcall", i32 1}
!3 = !{i32 1, !"amdgpu_code_object_version", i32 500}
!4 = !{i32 8, !"PIC Level", i32 0}
!5 = !{!"clang version 17.0.0 (http://10.4.0.1/dcutoolkit/driverruntime/llvm-project.git ff5bf917a679c83afe927af051a20b86fef7b07d)"}
!6 = !{ptr undef, !"hipsycl_kernel_dimension", i32 3}
!7 = distinct !{ptr undef, !"hipsycl_kernel_dimension", i32 3}
!8 = distinct !{ptr undef, !"hipsycl_kernel_dimension", i32 3}
!9 = distinct !{ptr undef, !"hipsycl_kernel_dimension", i32 3}
!10 = distinct !{ptr undef, !"hipsycl_kernel_dimension", i32 3}
!11 = distinct !{ptr undef, !"hipsycl_kernel_dimension", i32 3}
!12 = distinct !{ptr undef, !"hipsycl_kernel_dimension", i32 3}
!13 = distinct !{ptr undef, !"hipsycl_kernel_dimension", i32 3}
!14 = distinct !{null, !"hipsycl_kernel_dimension", i32 1}
!15 = !{ptr undef, !"hipsycl_kernel_dimension", i32 1}
!16 = !{!17}
!17 = distinct !{!17, !18, !"_Z18__acpp_sscp_kernelIN7hipsycl4glue15__sscp_dispatch18basic_parallel_forINS0_4sycl6detail7kernels15fill_kernel_usmIfEELi1EEEEvRKT_.old: argument 0"}
!18 = distinct !{!18, !"_Z18__acpp_sscp_kernelIN7hipsycl4glue15__sscp_dispatch18basic_parallel_forINS0_4sycl6detail7kernels15fill_kernel_usmIfEELi1EEEEvRKT_.old"}
!19 = !{!20, !20, i64 0}
!20 = !{!"float", !21, i64 0}
!21 = !{!"omnipotent char", !22, i64 0}
!22 = !{!"Simple C++ TBAA"}
;----------------- End AdaptiveCpp IR dump ---------------
;---------------- Begin AdaptiveCpp IR dump --------------
; AdaptiveCpp SSCP S2 IR dump; Compiling kernels: <Kernel:_Z18__acpp_sscp_kernelIN7hipsycl4glue15__sscp_dispatch20ndrange_parallel_forIZZ16profile_originalENK3$_0clERNS0_4sycl7handlerEEUlNS5_7nd_itemILi3EEEE_Li3EEEEvRKT_>, stage: final
source_filename = "/public/home/dtune/zzx/triton/gap-validation/next/uniform-dfcs.hjWXKt/tile-1024/pairs/masked-full//main.cpp"
target datalayout = "e-p:64:64-p1:64:64-p2:32:32-p3:32:32-p4:64:64-p5:32:32-p6:32:32-p7:160:256:256:32-p8:128:128-i64:64-v16:16-v24:32-v32:32-v48:64-v96:128-v192:256-v256:256-v512:512-v1024:1024-v2048:2048-n32:64-S32-A5-G1-ni:7:8"
target triple = "amdgcn-amd-amdhsa"

; Function Attrs: mustprogress nocallback nofree nosync nounwind willreturn memory(inaccessiblemem: readwrite)
declare void @llvm.assume(i1 noundef) #0

; Function Attrs: convergent mustprogress nocallback nofree nounwind willreturn
declare void @llvm.amdgcn.s.barrier() #1

declare hidden i64 @__ockl_get_local_id(i32 noundef) local_unnamed_addr #2

declare hidden i64 @__ockl_get_group_id(i32 noundef) local_unnamed_addr #2

declare hidden i64 @__ockl_get_num_groups(i32 noundef) local_unnamed_addr #2

; Function Attrs: mustprogress nocallback nofree nosync nounwind speculatable willreturn memory(none)
declare i32 @llvm.amdgcn.groupstaticsize() #3

; Function Attrs: nounwind
define amdgpu_kernel void @"_Z18__acpp_sscp_kernelIN7hipsycl4glue15__sscp_dispatch20ndrange_parallel_forIZZ16profile_originalENK3$_0clERNS0_4sycl7handlerEEUlNS5_7nd_itemILi3EEEE_Li3EEEEvRKT_"(ptr addrspace(1) %0, ptr addrspace(1) %1, i32 %2, i32 %3) #4 {
  %5 = addrspacecast ptr addrspace(1) %0 to ptr
  %6 = addrspacecast ptr addrspace(1) %1 to ptr
  call void @llvm.assume(i1 true) [ "align"(ptr %6, i64 32) ]
  call void @llvm.assume(i1 true) [ "align"(ptr %5, i64 32) ]
  %7 = call i64 @__ockl_get_group_id(i32 noundef 2) #5, !noalias !16
  %8 = icmp ult i64 %7, 33554431
  call void @llvm.assume(i1 %8), !noalias !16
  %9 = call i64 @__ockl_get_group_id(i32 noundef 1) #5, !noalias !16
  %10 = icmp ult i64 %9, 2147483647
  call void @llvm.assume(i1 %10), !noalias !16
  %11 = call i64 @__ockl_get_group_id(i32 noundef 0) #5, !noalias !16
  %12 = icmp ult i64 %11, 2147483647
  call void @llvm.assume(i1 %12), !noalias !16
  %13 = call i64 @__ockl_get_local_id(i32 noundef 2) #5, !noalias !19
  %14 = icmp ult i64 %13, 64
  call void @llvm.assume(i1 %14), !noalias !19
  %15 = call i64 @__ockl_get_local_id(i32 noundef 1) #5, !noalias !19
  %16 = icmp eq i64 %15, 0
  call void @llvm.assume(i1 %16), !noalias !19
  %17 = call i64 @__ockl_get_local_id(i32 noundef 0) #5, !noalias !19
  %18 = icmp eq i64 %17, 0
  call void @llvm.assume(i1 %18), !noalias !19
  %19 = call i64 @__ockl_get_num_groups(i32 noundef 2) #5, !noalias !22
  %20 = icmp ult i64 %19, 33554432
  call void @llvm.assume(i1 %20), !noalias !22
  %21 = call i64 @__ockl_get_num_groups(i32 noundef 1) #5, !noalias !22
  %22 = icmp ult i64 %21, 2147483648
  call void @llvm.assume(i1 %22), !noalias !22
  %23 = call i64 @__ockl_get_num_groups(i32 noundef 0) #5, !noalias !22
  %24 = icmp ult i64 %23, 2147483648
  call void @llvm.assume(i1 %24), !noalias !22
  %25 = call i64 @__ockl_get_group_id(i32 noundef 2) #5
  %26 = icmp ult i64 %25, 33554431
  call void @llvm.assume(i1 %26)
  %.tr.i = trunc i64 %25 to i32
  %27 = shl i32 %.tr.i, 10
  %28 = call i64 @__ockl_get_local_id(i32 noundef 0) #5
  %29 = icmp eq i64 %28, 0
  call void @llvm.assume(i1 %29)
  %30 = call i64 @__ockl_get_local_id(i32 noundef 1) #5
  %31 = icmp eq i64 %30, 0
  call void @llvm.assume(i1 %31)
  %32 = call i64 @__ockl_get_local_id(i32 noundef 2) #5
  %33 = icmp ult i64 %32, 64
  call void @llvm.assume(i1 %33)
  %.fr158.i = freeze i32 %3
  %.not.i = icmp eq i32 %.fr158.i, 0
  %34 = call noundef i32 @llvm.amdgcn.groupstaticsize()
  %35 = inttoptr i32 %34 to ptr addrspace(3)
  br i1 %.not.i, label %.lr.ph.split.us.i, label %.lr.ph.split.i

.lr.ph.split.us.i:                                ; preds = %.lr.ph.split.us.i, %4
  %36 = phi i64 [ %39, %.lr.ph.split.us.i ], [ %32, %4 ]
  %37 = trunc i64 %36 to i32
  %38 = getelementptr inbounds float, ptr addrspace(3) %35, i32 %37
  store float -7.000000e+00, ptr addrspace(3) %38, align 4, !tbaa !25
  %39 = add nuw nsw i64 %36, 64
  %40 = icmp ult i64 %36, 960
  br i1 %40, label %.lr.ph.split.us.i, label %.lr.ph157.i, !llvm.loop !29

.lr.ph157.i:                                      ; preds = %_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit.i.i.i, %.lr.ph.split.us.i
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  %41 = call i64 @__ockl_get_local_id(i32 noundef 0) #5
  %42 = icmp eq i64 %41, 0
  call void @llvm.assume(i1 %42)
  %43 = call i64 @__ockl_get_local_id(i32 noundef 1) #5
  %44 = icmp eq i64 %43, 0
  call void @llvm.assume(i1 %44)
  %45 = call i64 @__ockl_get_local_id(i32 noundef 2) #5
  %46 = icmp ult i64 %45, 64
  call void @llvm.assume(i1 %46)
  %47 = call i32 @llvm.amdgcn.groupstaticsize()
  %48 = inttoptr i32 %47 to ptr addrspace(3)
  br label %61

.lr.ph.split.i:                                   ; preds = %_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit.i.i.i, %4
  %49 = phi i64 [ %59, %_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit.i.i.i ], [ %32, %4 ]
  %50 = trunc i64 %49 to i32
  %51 = add i32 %27, %50
  %52 = icmp slt i32 %51, %2
  br i1 %52, label %53, label %_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit.i.i.i

53:                                               ; preds = %.lr.ph.split.i
  %54 = sext i32 %51 to i64
  %55 = getelementptr inbounds float, ptr %5, i64 %54
  %56 = load float, ptr %55, align 4, !tbaa !25
  br label %_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit.i.i.i

_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit.i.i.i:  ; preds = %53, %.lr.ph.split.i
  %57 = phi float [ %56, %53 ], [ -7.000000e+00, %.lr.ph.split.i ]
  %58 = getelementptr inbounds float, ptr addrspace(3) %35, i32 %50
  store float %57, ptr addrspace(3) %58, align 4, !tbaa !25
  %59 = add nuw nsw i64 %49, 64
  %60 = icmp ult i64 %49, 960
  br i1 %60, label %.lr.ph.split.i, label %.lr.ph157.i, !llvm.loop !29

61:                                               ; preds = %_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit2.i.i.i, %.lr.ph157.i
  %62 = phi i64 [ %45, %.lr.ph157.i ], [ %71, %_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit2.i.i.i ]
  %63 = trunc i64 %62 to i32
  %64 = add i32 %27, %63
  %65 = icmp slt i32 %64, %2
  br i1 %65, label %66, label %_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit2.i.i.i

66:                                               ; preds = %61
  %67 = getelementptr inbounds float, ptr addrspace(3) %48, i32 %63
  %68 = load float, ptr addrspace(3) %67, align 4, !tbaa !25
  %69 = sext i32 %64 to i64
  %70 = getelementptr inbounds float, ptr %6, i64 %69
  store float %68, ptr %70, align 4, !tbaa !25
  br label %_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit2.i.i.i

_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit2.i.i.i: ; preds = %66, %61
  %71 = add nuw nsw i64 %62, 64
  %72 = icmp ult i64 %62, 960
  br i1 %72, label %61, label %"_Z18__acpp_sscp_kernelIN7hipsycl4glue15__sscp_dispatch20ndrange_parallel_forIZZ16profile_originalENK3$_0clERNS0_4sycl7handlerEEUlNS5_7nd_itemILi3EEEE_Li3EEEEvRKT_.old.exit", !llvm.loop !31

"_Z18__acpp_sscp_kernelIN7hipsycl4glue15__sscp_dispatch20ndrange_parallel_forIZZ16profile_originalENK3$_0clERNS0_4sycl7handlerEEUlNS5_7nd_itemILi3EEEE_Li3EEEEvRKT_.old.exit": ; preds = %_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit2.i.i.i
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  ret void
}

attributes #0 = { mustprogress nocallback nofree nosync nounwind willreturn memory(inaccessiblemem: readwrite) }
attributes #1 = { convergent mustprogress nocallback nofree nounwind willreturn }
attributes #2 = { "no-trapping-math"="true" "stack-protector-buffer-size"="8" }
attributes #3 = { mustprogress nocallback nofree nosync nounwind speculatable willreturn memory(none) }
attributes #4 = { nounwind "amdgpu-flat-work-group-size"="64,64" }
attributes #5 = { nounwind }

!llvm.module.flags = !{!0, !1, !2, !3, !4}
!llvm.ident = !{!5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5}
!hipsycl.sscp.annotations = !{!6, !7, !8, !9, !10, !11, !12, !13, !14, !15}

!0 = !{i32 1, !"wchar_size", i32 4}
!1 = !{i32 7, !"uwtable", i32 2}
!2 = !{i32 4, !"amdgpu_hostcall", i32 1}
!3 = !{i32 1, !"amdgpu_code_object_version", i32 500}
!4 = !{i32 8, !"PIC Level", i32 0}
!5 = !{!"clang version 17.0.0 (http://10.4.0.1/dcutoolkit/driverruntime/llvm-project.git ff5bf917a679c83afe927af051a20b86fef7b07d)"}
!6 = !{ptr undef, !"hipsycl_kernel_dimension", i32 3}
!7 = distinct !{ptr undef, !"hipsycl_kernel_dimension", i32 3}
!8 = distinct !{null, !"hipsycl_kernel_dimension", i32 3}
!9 = distinct !{ptr undef, !"hipsycl_kernel_dimension", i32 3}
!10 = distinct !{ptr undef, !"hipsycl_kernel_dimension", i32 3}
!11 = distinct !{ptr undef, !"hipsycl_kernel_dimension", i32 3}
!12 = distinct !{ptr undef, !"hipsycl_kernel_dimension", i32 3}
!13 = distinct !{ptr undef, !"hipsycl_kernel_dimension", i32 3}
!14 = !{ptr undef, !"hipsycl_kernel_dimension", i32 1}
!15 = distinct !{ptr undef, !"hipsycl_kernel_dimension", i32 1}
!16 = !{!17}
!17 = distinct !{!17, !18, !"_ZN7hipsycl4sycl6detail12get_group_idILi3EEENS0_2idIXT_EEEv: argument 0"}
!18 = distinct !{!18, !"_ZN7hipsycl4sycl6detail12get_group_idILi3EEENS0_2idIXT_EEEv"}
!19 = !{!20}
!20 = distinct !{!20, !21, !"_ZN7hipsycl4sycl6detail12get_local_idILi3EEENS0_2idIXT_EEEv: argument 0"}
!21 = distinct !{!21, !"_ZN7hipsycl4sycl6detail12get_local_idILi3EEENS0_2idIXT_EEEv"}
!22 = !{!23}
!23 = distinct !{!23, !24, !"_ZN7hipsycl4sycl6detail13get_grid_sizeILi3EEENS0_5rangeIXT_EEEv: argument 0"}
!24 = distinct !{!24, !"_ZN7hipsycl4sycl6detail13get_grid_sizeILi3EEENS0_5rangeIXT_EEEv"}
!25 = !{!26, !26, i64 0}
!26 = !{!"float", !27, i64 0}
!27 = !{!"omnipotent char", !28, i64 0}
!28 = !{!"Simple C++ TBAA"}
!29 = distinct !{!29, !30}
!30 = !{!"llvm.loop.mustprogress"}
!31 = distinct !{!31, !30}
;----------------- End AdaptiveCpp IR dump ---------------
;---------------- Begin AdaptiveCpp IR dump --------------
; AdaptiveCpp SSCP S2 IR dump; Compiling kernels: <Kernel:_Z18__acpp_sscp_kernelIN7hipsycl4glue15__sscp_dispatch20ndrange_parallel_forIZZ19profile_specializedENK3$_0clERNS0_4sycl7handlerEEUlNS5_7nd_itemILi3EEEE_Li3EEEEvRKT_>, stage: final
source_filename = "/public/home/dtune/zzx/triton/gap-validation/next/uniform-dfcs.hjWXKt/tile-1024/pairs/masked-full//main.cpp"
target datalayout = "e-p:64:64-p1:64:64-p2:32:32-p3:32:32-p4:64:64-p5:32:32-p6:32:32-p7:160:256:256:32-p8:128:128-i64:64-v16:16-v24:32-v32:32-v48:64-v96:128-v192:256-v256:256-v512:512-v1024:1024-v2048:2048-n32:64-S32-A5-G1-ni:7:8"
target triple = "amdgcn-amd-amdhsa"

; Function Attrs: mustprogress nocallback nofree nosync nounwind willreturn memory(inaccessiblemem: readwrite)
declare void @llvm.assume(i1 noundef) #0

; Function Attrs: convergent mustprogress nocallback nofree nounwind willreturn
declare void @llvm.amdgcn.s.barrier() #1

declare hidden i64 @__ockl_get_local_id(i32 noundef) local_unnamed_addr #2

declare hidden i64 @__ockl_get_group_id(i32 noundef) local_unnamed_addr #2

declare hidden i64 @__ockl_get_num_groups(i32 noundef) local_unnamed_addr #2

; Function Attrs: mustprogress nocallback nofree nosync nounwind speculatable willreturn memory(none)
declare i32 @llvm.amdgcn.groupstaticsize() #3

; Function Attrs: nounwind
define amdgpu_kernel void @"_Z18__acpp_sscp_kernelIN7hipsycl4glue15__sscp_dispatch20ndrange_parallel_forIZZ19profile_specializedENK3$_0clERNS0_4sycl7handlerEEUlNS5_7nd_itemILi3EEEE_Li3EEEEvRKT_"(ptr addrspace(1) %0, ptr addrspace(1) %1, i32 %2, i32 %3) #4 {
  %5 = addrspacecast ptr addrspace(1) %0 to ptr
  %6 = addrspacecast ptr addrspace(1) %1 to ptr
  call void @llvm.assume(i1 true) [ "align"(ptr %6, i64 32) ]
  call void @llvm.assume(i1 true) [ "align"(ptr %5, i64 32) ]
  %7 = call i64 @__ockl_get_group_id(i32 noundef 2) #5, !noalias !16
  %8 = icmp ult i64 %7, 33554431
  call void @llvm.assume(i1 %8), !noalias !16
  %9 = call i64 @__ockl_get_group_id(i32 noundef 1) #5, !noalias !16
  %10 = icmp ult i64 %9, 2147483647
  call void @llvm.assume(i1 %10), !noalias !16
  %11 = call i64 @__ockl_get_group_id(i32 noundef 0) #5, !noalias !16
  %12 = icmp ult i64 %11, 2147483647
  call void @llvm.assume(i1 %12), !noalias !16
  %13 = call i64 @__ockl_get_local_id(i32 noundef 2) #5, !noalias !19
  %14 = icmp ult i64 %13, 64
  call void @llvm.assume(i1 %14), !noalias !19
  %15 = call i64 @__ockl_get_local_id(i32 noundef 1) #5, !noalias !19
  %16 = icmp eq i64 %15, 0
  call void @llvm.assume(i1 %16), !noalias !19
  %17 = call i64 @__ockl_get_local_id(i32 noundef 0) #5, !noalias !19
  %18 = icmp eq i64 %17, 0
  call void @llvm.assume(i1 %18), !noalias !19
  %19 = call i64 @__ockl_get_num_groups(i32 noundef 2) #5, !noalias !22
  %20 = icmp ult i64 %19, 33554432
  call void @llvm.assume(i1 %20), !noalias !22
  %21 = call i64 @__ockl_get_num_groups(i32 noundef 1) #5, !noalias !22
  %22 = icmp ult i64 %21, 2147483648
  call void @llvm.assume(i1 %22), !noalias !22
  %23 = call i64 @__ockl_get_num_groups(i32 noundef 0) #5, !noalias !22
  %24 = icmp ult i64 %23, 2147483648
  call void @llvm.assume(i1 %24), !noalias !22
  %25 = call i64 @__ockl_get_group_id(i32 noundef 2) #5
  %26 = icmp ult i64 %25, 33554431
  call void @llvm.assume(i1 %26)
  %.tr.i = trunc i64 %25 to i32
  %27 = shl i32 %.tr.i, 10
  %.not.i = icmp eq i32 %3, 0
  %28 = call i64 @__ockl_get_local_id(i32 noundef 0) #5
  %29 = icmp eq i64 %28, 0
  call void @llvm.assume(i1 %29)
  %30 = call i64 @__ockl_get_local_id(i32 noundef 1) #5
  %31 = icmp eq i64 %30, 0
  call void @llvm.assume(i1 %31)
  %32 = call i64 @__ockl_get_local_id(i32 noundef 2) #5
  %33 = icmp ult i64 %32, 64
  call void @llvm.assume(i1 %33)
  %34 = call noundef i32 @llvm.amdgcn.groupstaticsize()
  %35 = inttoptr i32 %34 to ptr addrspace(3)
  br i1 %.not.i, label %_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit2.i.i.i.i, label %.lr.ph.i

._crit_edge.i:                                    ; preds = %_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit4.i.i.i.i
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  br label %.lr.ph168.i

.lr.ph.i:                                         ; preds = %_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit4.i.i.i.i, %4
  %36 = phi i64 [ %46, %_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit4.i.i.i.i ], [ %32, %4 ]
  %37 = trunc i64 %36 to i32
  %38 = add i32 %27, %37
  %39 = icmp slt i32 %38, %2
  br i1 %39, label %40, label %_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit4.i.i.i.i

40:                                               ; preds = %.lr.ph.i
  %41 = sext i32 %38 to i64
  %42 = getelementptr inbounds float, ptr %5, i64 %41
  %43 = load float, ptr %42, align 4, !tbaa !25
  br label %_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit4.i.i.i.i

_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit4.i.i.i.i: ; preds = %40, %.lr.ph.i
  %44 = phi float [ %43, %40 ], [ -7.000000e+00, %.lr.ph.i ]
  %45 = getelementptr inbounds float, ptr addrspace(3) %35, i32 %37
  store float %44, ptr addrspace(3) %45, align 4, !tbaa !25
  %46 = add nuw nsw i64 %36, 64
  %47 = icmp ult i64 %36, 960
  br i1 %47, label %.lr.ph.i, label %._crit_edge.i, !llvm.loop !29

._crit_edge166.i:                                 ; preds = %_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit2.i.i.i.i
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  br label %.lr.ph168.i

_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit2.i.i.i.i: ; preds = %_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit2.i.i.i.i, %4
  %48 = phi i64 [ %51, %_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit2.i.i.i.i ], [ %32, %4 ]
  %49 = trunc i64 %48 to i32
  %50 = getelementptr inbounds float, ptr addrspace(3) %35, i32 %49
  store float -7.000000e+00, ptr addrspace(3) %50, align 4, !tbaa !25
  %51 = add nuw nsw i64 %48, 64
  %52 = icmp ult i64 %48, 960
  br i1 %52, label %_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit2.i.i.i.i, label %._crit_edge166.i, !llvm.loop !31

.lr.ph168.i:                                      ; preds = %._crit_edge166.i, %._crit_edge.i
  fence syncscope("workgroup") acquire
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  %53 = call i64 @__ockl_get_local_id(i32 noundef 0) #5
  %54 = icmp eq i64 %53, 0
  call void @llvm.assume(i1 %54)
  %55 = call i64 @__ockl_get_local_id(i32 noundef 1) #5
  %56 = icmp eq i64 %55, 0
  call void @llvm.assume(i1 %56)
  %57 = call i64 @__ockl_get_local_id(i32 noundef 2) #5
  %58 = icmp ult i64 %57, 64
  call void @llvm.assume(i1 %58)
  %59 = call i32 @llvm.amdgcn.groupstaticsize()
  %60 = inttoptr i32 %59 to ptr addrspace(3)
  br label %61

61:                                               ; preds = %_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit.i.i.i.i, %.lr.ph168.i
  %62 = phi i64 [ %57, %.lr.ph168.i ], [ %71, %_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit.i.i.i.i ]
  %63 = trunc i64 %62 to i32
  %64 = add i32 %27, %63
  %65 = icmp slt i32 %64, %2
  br i1 %65, label %66, label %_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit.i.i.i.i

66:                                               ; preds = %61
  %67 = getelementptr inbounds float, ptr addrspace(3) %60, i32 %63
  %68 = load float, ptr addrspace(3) %67, align 4, !tbaa !25
  %69 = sext i32 %64 to i64
  %70 = getelementptr inbounds float, ptr %6, i64 %69
  store float %68, ptr %70, align 4, !tbaa !25
  br label %_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit.i.i.i.i

_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit.i.i.i.i: ; preds = %66, %61
  %71 = add nuw nsw i64 %62, 64
  %72 = icmp ult i64 %62, 960
  br i1 %72, label %61, label %"_Z18__acpp_sscp_kernelIN7hipsycl4glue15__sscp_dispatch20ndrange_parallel_forIZZ19profile_specializedENK3$_0clERNS0_4sycl7handlerEEUlNS5_7nd_itemILi3EEEE_Li3EEEEvRKT_.old.exit", !llvm.loop !32

"_Z18__acpp_sscp_kernelIN7hipsycl4glue15__sscp_dispatch20ndrange_parallel_forIZZ19profile_specializedENK3$_0clERNS0_4sycl7handlerEEUlNS5_7nd_itemILi3EEEE_Li3EEEEvRKT_.old.exit": ; preds = %_ZNK7hipsycl4sycl5rangeILi3EE4sizeEv.exit.i.i.i.i
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  ret void
}

attributes #0 = { mustprogress nocallback nofree nosync nounwind willreturn memory(inaccessiblemem: readwrite) }
attributes #1 = { convergent mustprogress nocallback nofree nounwind willreturn }
attributes #2 = { "no-trapping-math"="true" "stack-protector-buffer-size"="8" }
attributes #3 = { mustprogress nocallback nofree nosync nounwind speculatable willreturn memory(none) }
attributes #4 = { nounwind "amdgpu-flat-work-group-size"="64,64" }
attributes #5 = { nounwind }

!llvm.module.flags = !{!0, !1, !2, !3, !4}
!llvm.ident = !{!5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5, !5}
!hipsycl.sscp.annotations = !{!6, !7, !8, !9, !10, !11, !12, !13, !14, !15}

!0 = !{i32 1, !"wchar_size", i32 4}
!1 = !{i32 7, !"uwtable", i32 2}
!2 = !{i32 4, !"amdgpu_hostcall", i32 1}
!3 = !{i32 1, !"amdgpu_code_object_version", i32 500}
!4 = !{i32 8, !"PIC Level", i32 0}
!5 = !{!"clang version 17.0.0 (http://10.4.0.1/dcutoolkit/driverruntime/llvm-project.git ff5bf917a679c83afe927af051a20b86fef7b07d)"}
!6 = !{ptr undef, !"hipsycl_kernel_dimension", i32 3}
!7 = distinct !{ptr undef, !"hipsycl_kernel_dimension", i32 3}
!8 = distinct !{ptr undef, !"hipsycl_kernel_dimension", i32 3}
!9 = distinct !{ptr undef, !"hipsycl_kernel_dimension", i32 3}
!10 = distinct !{ptr undef, !"hipsycl_kernel_dimension", i32 3}
!11 = distinct !{ptr undef, !"hipsycl_kernel_dimension", i32 3}
!12 = distinct !{null, !"hipsycl_kernel_dimension", i32 3}
!13 = distinct !{ptr undef, !"hipsycl_kernel_dimension", i32 3}
!14 = !{ptr undef, !"hipsycl_kernel_dimension", i32 1}
!15 = distinct !{ptr undef, !"hipsycl_kernel_dimension", i32 1}
!16 = !{!17}
!17 = distinct !{!17, !18, !"_ZN7hipsycl4sycl6detail12get_group_idILi3EEENS0_2idIXT_EEEv: argument 0"}
!18 = distinct !{!18, !"_ZN7hipsycl4sycl6detail12get_group_idILi3EEENS0_2idIXT_EEEv"}
!19 = !{!20}
!20 = distinct !{!20, !21, !"_ZN7hipsycl4sycl6detail12get_local_idILi3EEENS0_2idIXT_EEEv: argument 0"}
!21 = distinct !{!21, !"_ZN7hipsycl4sycl6detail12get_local_idILi3EEENS0_2idIXT_EEEv"}
!22 = !{!23}
!23 = distinct !{!23, !24, !"_ZN7hipsycl4sycl6detail13get_grid_sizeILi3EEENS0_5rangeIXT_EEEv: argument 0"}
!24 = distinct !{!24, !"_ZN7hipsycl4sycl6detail13get_grid_sizeILi3EEENS0_5rangeIXT_EEEv"}
!25 = !{!26, !26, i64 0}
!26 = !{!"float", !27, i64 0}
!27 = !{!"omnipotent char", !28, i64 0}
!28 = !{!"Simple C++ TBAA"}
!29 = distinct !{!29, !30}
!30 = !{!"llvm.loop.mustprogress"}
!31 = distinct !{!31, !30}
!32 = distinct !{!32, !30}
;----------------- End AdaptiveCpp IR dump ---------------
